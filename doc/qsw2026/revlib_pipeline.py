#!/usr/bin/env python3
"""RevLib .real -> Qiskit -> MCT replacement -> pyzx / T-par / Qiskit / T-OPT.

MCT replacement methods (one output circuit per method):
  native : Qiskit's own MCX (baseline)
  fig10  : dirty-ancilla chain (fig9 is a backward-compatible alias). Intermediate AND gadgets are
           relative-phase Toffolis (RTOF, 4 T each) and the gates touching the
           target are exact, so the relative phases cancel.
  fig12  : single dirty ancilla construction g0,g1,g2=g0,g3=g1 (Fig 12). The
           inputs are split in halves; each half is the dirty-ancilla pool of
           the other half's fig10 chain.
  clean-rtof: exact MCT with a reusable zero-initialized RTOF V-chain.
  chained-experimental: literal fig-1anc-mct-chain with fig-prop2-and recursive
           gates and the fig-rtof two-control base case. This construction is
           NOT an exact MCT under this interpretation; use only for experiments.
  iwz-exact: single-dirty-ancilla construction using the paper's RTOF without
           its outer Hadamards, followed by its adjoint and F's adjoint.
  iwz-drawn-experimental: same construction with the two repeated gates as
           drawn rather than their adjoints; not generally an exact MCT.

The iwz methods use the paper's RTOF for F's two-control base case. For larger
F they use an exact single-ancilla MCT plus a control-dependent phase; this is
a valid relative-phase MCT, but not the paper's fig-prop2-and recursion.

Usage:
  python revlib_pipeline.py bench.real --methods chained-experimental --check
  python revlib_pipeline.py --benchmark-suite --methods iwz-exact --check
  # Writes a LaTeX T-count table to out/results.tex; override with --latex.
Build optimizers with doc/qsw2026/build_optimizers.sh. TPAR_BIN and TOPT_BIN
override their default paths under build/optimizers/bin.
"""
import argparse, os, re, subprocess, sys, tempfile
from pathlib import Path
import numpy as np
from qiskit import QuantumCircuit, transpile
from qiskit.circuit.library import RCCXGate
from qiskit.quantum_info import Operator

BASIS = ["h", "t", "tdg", "s", "sdg", "x", "z", "cx"]
REPO_ROOT = Path(__file__).resolve().parents[2]
OPTIMIZER_BIN_DIR = REPO_ROOT / "build" / "optimizers" / "bin"
BENCHMARK_REPO = "https://github.com/elsa-lab/Real2QASM.git"
BENCHMARK_REVISION = "69076153a637cb9a9f5044db6179817208c834f6"
BENCHMARK_NAMES = (
    "3_17_13", "4_49_16", "4gt10-v1_81", "4mod5-v1_22", "4mod7-v0_94",
    "alu-v0_26", "decod24-v0_38", "ham3_102", "ham7_104", "hwb4_52",
    "hwb5_55", "hwb6_58", "mini-alu_167", "mod5adder_127", "rd32-v0_66",
    "rd53_138", "sym6_145", "majority_239", "mod8-10_177",
)
LARGE_MCT_BENCHMARK_NAMES = ("sqn_258", "sqrt8_260", "root_255", "cycle10_2_110")


def benchmark_suite(cache, names=BENCHMARK_NAMES):
    """Clone the pinned mirror once and return the selected benchmark paths."""
    cache = Path(cache).resolve()
    if not cache.exists():
        cache.parent.mkdir(parents=True, exist_ok=True)
        print(f"Cloning RevLib benchmark mirror into {cache}", file=sys.stderr)
        with tempfile.TemporaryDirectory(dir=cache.parent, prefix=".revlib-clone-") as tmp:
            checkout = Path(tmp) / "mirror"
            subprocess.run(["git", "clone", "--quiet", "--no-checkout",
                            BENCHMARK_REPO, str(checkout)], check=True)
            subprocess.run(["git", "-C", str(checkout), "checkout", "--quiet",
                            "--detach", BENCHMARK_REVISION], check=True)
            checkout.rename(cache)
    if not cache.is_dir():
        raise ValueError(f"benchmark cache is not a directory: {cache}")
    git = ["git", "-C", str(cache)]
    top = subprocess.run(git + ["rev-parse", "--show-toplevel"], check=True,
                         capture_output=True, text=True).stdout.strip()
    revision = subprocess.run(git + ["rev-parse", "HEAD"], check=True,
                              capture_output=True, text=True).stdout.strip()
    if Path(top).resolve() != cache or revision != BENCHMARK_REVISION:
        raise ValueError(f"benchmark cache is not the pinned mirror checkout: {cache}")
    relative_paths = ["LICENSE"] + [f"source/{name}.real" for name in names]
    missing = [path for path in relative_paths if not (cache / path).is_file()]
    if missing:
        raise ValueError(f"benchmark cache is missing files: {', '.join(missing)}")
    changes = subprocess.run(git + ["status", "--porcelain", "--", *relative_paths],
                             check=True, capture_output=True, text=True).stdout
    if changes:
        raise ValueError(f"benchmark cache has modified or untracked suite files:\n{changes}")
    return [cache / path for path in relative_paths[1:]]


# ---------------------------------------------------------------- RevLib ---
def parse_real(path):
    """Returns (variables, gates); gate = (kind, [(var, positive)...])."""
    vars_, gates, body = [], [], False
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.split("#")[0].strip()
        if not line:
            continue
        tok = line.split()
        if tok[0] == ".variables":
            vars_ = tok[1:]
        elif tok[0] == ".begin":
            body = True
        elif tok[0] == ".end":
            body = False
        elif body:
            m = re.fullmatch(r"([a-z]+)(\d+)", tok[0])
            if not m:
                raise ValueError(f"bad gate line: {line}")
            kind, n = m.group(1), int(m.group(2))
            lines = [(t.lstrip("-"), not t.startswith("-")) for t in tok[1:]]
            if len(lines) != n:
                raise ValueError(f"arity mismatch: {line}")
            gates.append((kind, lines))
    if not vars_:
        raise ValueError("no .variables found")
    return vars_, gates


# ------------------------------------------------------- MCT constructions ---
def _tof(qc, c1, c2, t, relative):
    (qc.rccx if relative else qc.ccx)(c1, c2, t)


def mct_chain(qc, ctrls, tgt, dirty):
    """Exact MCT using len(ctrls)-2 dirty ancillae, relative-phase AND gadgets."""
    m = len(ctrls)
    if m == 0:
        qc.x(tgt)
    elif m == 1:
        qc.cx(ctrls[0], tgt)
    elif m == 2:
        qc.ccx(ctrls[0], ctrls[1], tgt)
    else:
        x, a = ctrls, list(dirty[: m - 2])

        def sweep():
            _tof(qc, x[m - 1], a[m - 3], tgt, False)  # output gadget: exact
            for i in range(m - 2, 1, -1):
                _tof(qc, x[i], a[i - 2], a[i - 1], True)
            _tof(qc, x[0], x[1], a[0], True)
            for i in range(2, m - 1):
                _tof(qc, x[i], a[i - 2], a[i - 1], True)

        sweep()
        sweep()


def mct_single_ancilla(qc, ctrls, tgt, anc):
    """Fig 12: g0 g1 g0 g1 with one dirty ancilla `anc`."""
    h = (len(ctrls) + 1) // 2
    A, B = ctrls[:h], ctrls[h:]
    for _ in range(2):
        mct_chain(qc, A, anc, B)           # g0 / g2: anc ^= AND(A)
        mct_chain(qc, B + [anc], tgt, A)   # g1 / g3: tgt ^= AND(B) & anc


def mct_clean_rtof(qc, ctrls, tgt, clean):
    """MCT using n-2 clean qubits, restored to zero after each gate."""
    n = len(ctrls)
    if n < 3:
        mct_chain(qc, ctrls, tgt, [])
        return
    if len(clean) < n - 2:
        raise ValueError(f"{n} controls require {n - 2} clean ancillas")
    chain = [(ctrls[0], ctrls[1], clean[0])]
    chain.extend((ctrls[i], clean[i - 2], clean[i - 1]) for i in range(2, n - 1))
    for c1, c2, work in chain:
        qc.rccx(c1, c2, work)
    qc.ccx(ctrls[-1], clean[n - 3], tgt)
    for c1, c2, work in reversed(chain):
        qc.append(RCCXGate().inverse(), [c1, c2, work])


def iwz_paper(qc, x, y, target):
    """Paper's RTOF with its outer Hadamards removed."""
    qc.tdg(target)
    qc.cx(target, x)
    qc.cx(y, target)
    qc.cx(x, y)
    qc.t(x)
    qc.tdg(y)
    qc.t(target)
    qc.cx(x, y)
    qc.cx(y, target)
    qc.cx(target, x)


def rtof_paper(qc, x, y, target):
    """Four-T RTOF from doc/qsw2026/fig-rtof.tex."""
    qc.h(target)
    iwz_paper(qc, x, y, target)
    qc.h(target)


def single_ancilla_relative_mct(qc, ctrls, target, anc):
    """Relative-phase MCT, restoring anc; uses the paper's RTOF for two controls."""
    if len(ctrls) < 2:
        mct_chain(qc, ctrls, target, [])
    elif len(ctrls) == 2:
        rtof_paper(qc, ctrls[0], ctrls[1], target)
    else:
        mct_single_ancilla(qc, ctrls, target, anc)
        # Match the RTOF's i phase when its first two controls are both 1.
        qc.t(ctrls[0])
        qc.t(ctrls[1])
        qc.cx(ctrls[0], ctrls[1])
        qc.tdg(ctrls[1])
        qc.cx(ctrls[0], ctrls[1])


def mct_iwz(qc, ctrls, target, anc, *, uncompute):
    """Diagram with F borrowing the last control; optionally use adjoints."""
    prefix, g = ctrls[:-1], ctrls[-1]
    f = QuantumCircuit(len(prefix) + 2, name="relative_mct")
    single_ancilla_relative_mct(f, list(range(len(prefix))), len(prefix),
                                len(prefix) + 1)
    f_gate = f.to_gate()
    phase = QuantumCircuit(3, name="iwz")
    iwz_paper(phase, 0, 1, 2)
    phase_gate = phase.to_gate()
    f_wires = list(prefix) + [anc, g]

    qc.h(target)
    qc.append(phase_gate, [g, target, anc])
    qc.append(f_gate, f_wires)
    qc.append(phase_gate.inverse() if uncompute else phase_gate,
              [g, target, anc])
    qc.append(f_gate.inverse() if uncompute else f_gate, f_wires)
    qc.h(target)


def mct_rp1_paper(qc, ctrls, anc, target):
    """Interpret fig-prop2-and recursively, terminating at the paper's RTOF."""
    if len(ctrls) == 1:
        qc.cx(ctrls[0], target)
        return
    if len(ctrls) == 2:
        rtof_paper(qc, ctrls[0], ctrls[1], target)
        return
    b = ctrls[-1]
    k = ctrls[0]
    qc.h(anc)
    qc.h(target)
    qc.cx(target, anc)
    qc.cx(anc, b)
    qc.t(b)
    qc.tdg(anc)
    qc.cx(b, anc)
    mct_rp1_paper(qc, ctrls[:-1], k, b)
    qc.cx(b, anc)
    qc.tdg(b)
    qc.t(anc)
    qc.cx(anc, b)
    qc.cx(target, anc)
    qc.h(anc)
    qc.h(target)


def mct_chained_experimental(qc, ctrls, target, anc):
    """Interpret fig-1anc-mct-chain; not equivalent to MCT for all inputs."""
    b = ctrls[-1]
    qc.h(target)
    qc.cx(target, anc)
    qc.cx(anc, b)
    qc.t(b)
    qc.tdg(anc)
    qc.cx(b, anc)
    mct_rp1_paper(qc, ctrls[:-1], anc, b)
    qc.cx(b, anc)
    qc.tdg(b)
    qc.t(anc)
    qc.cx(anc, b)
    qc.cx(target, anc)
    qc.h(target)
    # Exact MCZ on ctrls and anc; target is borrowed and restored.
    qc.h(anc)
    mct_rp1_paper(qc, ctrls[:-1], b, anc)
    #mct_single_ancilla(qc, ctrls, anc, target)
    qc.h(anc)


def apply_mct(qc, ctrls, tgt, method, spare):
    """spare: dedicated clean wires for clean-rtof; otherwise dirty wires."""
    if method == "native" or len(ctrls) < 3:
        if len(ctrls) < 3:
            mct_chain(qc, ctrls, tgt, [])
        else:
            qc.mcx(ctrls, tgt)
    elif method in ("fig9", "fig10"):
        mct_chain(qc, ctrls, tgt, spare)
    elif method == "fig12":
        mct_single_ancilla(qc, ctrls, tgt, spare[0])
    elif method == "clean-rtof":
        mct_clean_rtof(qc, ctrls, tgt, spare)
    elif method == "chained-experimental":
        mct_chained_experimental(qc, ctrls, tgt, spare[0])
    elif method in ("iwz-exact", "iwz-drawn-experimental"):
        mct_iwz(qc, ctrls, tgt, spare[0], uncompute=(method == "iwz-exact"))
    else:
        raise ValueError(method)


def extra_wires_needed(gates, nvars, method):
    need = 0
    for kind, lines in gates:
        if kind not in ("t", "f"):
            continue
        # A controlled Fredkin decomposes into an MCT with one extra control.
        k = len(lines) - 1
        free = nvars - len(lines)
        if method in ("fig9", "fig10") and k >= 3:
            need = max(need, k - 2 - free)
        if method == "clean-rtof" and k >= 3:
            need = max(need, k - 2)
        if method in ("fig12", "chained-experimental", "iwz-exact",
                      "iwz-drawn-experimental") and k >= 3:
            need = max(need, 1 - free)
    return max(need, 0)


def ancilla_counts(path, method):
    """Return added clean/dirty wires and peak dirty wires borrowed from inputs."""
    variables, gates = parse_real(path)
    added = extra_wires_needed(gates, len(variables), method)
    peak_borrowed = 0
    for kind, lines in gates:
        if kind not in ("t", "f") or len(lines) - 1 < 3:
            continue
        free = len(variables) - len(lines)
        if method in ("fig9", "fig10"):
            peak_borrowed = max(peak_borrowed, min(len(lines) - 3, free))
        elif method in ("fig12", "chained-experimental", "iwz-exact",
                        "iwz-drawn-experimental"):
            peak_borrowed = max(peak_borrowed, min(1, free))
    return {
        "clean_added": added if method == "clean-rtof" else 0,
        "dirty_added": added if method != "clean-rtof" else 0,
        "dirty_borrowed_peak": peak_borrowed,
    }


def real_to_qiskit(path, method):
    vars_, gates = parse_real(path)
    idx = {v: i for i, v in enumerate(vars_)}
    extra = extra_wires_needed(gates, len(vars_), method)
    qc = QuantumCircuit(len(vars_) + extra, name=os.path.basename(path))
    for kind, lines in gates:
        q = [(idx[v], pos) for v, pos in lines]
        flips = [w for w, pos in q if not pos]
        for w in flips:
            qc.x(w)
        wires = [w for w, _ in q]
        if method == "clean-rtof":
            spare = list(range(len(vars_), qc.num_qubits))
        else:
            spare = [w for w in range(qc.num_qubits) if w not in wires]
        if kind == "t":
            apply_mct(qc, wires[:-1], wires[-1], method, spare)
        elif kind == "f":
            a, b = wires[-2], wires[-1]
            qc.cx(b, a)
            sp = [w for w in spare]
            apply_mct(qc, wires[:-2] + [a], b, method, sp)
            qc.cx(b, a)
        elif kind == "p" and len(wires) == 3:  # Peres
            qc.ccx(*wires)
            qc.cx(wires[0], wires[1])
        else:
            raise NotImplementedError(f"gate kind {kind!r}")
        for w in flips:
            qc.x(w)
    return qc


# ---------------------------------------------------------------- helpers ---
def to_clifford_t(qc, level=0):
    return transpile(qc, basis_gates=BASIS, optimization_level=level)


def t_count(qc):
    ops = qc.count_ops()
    return ops.get("t", 0) + ops.get("tdg", 0)


def to_dotqc(qc):
    names = [f"q{i}" for i in range(qc.num_qubits)]
    m = {"h": "H", "t": "T", "tdg": "T*", "s": "P", "sdg": "P*", "x": "X", "z": "Z"}
    out = [".v " + " ".join(names), ".i " + " ".join(names), ".o " + " ".join(names), "BEGIN"]
    for inst in qc.data:
        n = inst.operation.name
        w = [names[qc.find_bit(b).index] for b in inst.qubits]
        out.append("tof " + " ".join(w) if n == "cx" else f"{m[n]} {w[0]}")
    out.append("END")
    return "\n".join(out) + "\n"


def from_dotqc(text, nq):
    m = {"H": "h", "T": "t", "T*": "tdg", "P": "s", "P*": "sdg", "X": "x", "Z": "z"}
    qc = QuantumCircuit(nq)
    body = False
    ended = False
    declarations = {}
    expected = [f"q{i}" for i in range(nq)]
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        if not body and not ended and line.startswith("."):
            key, *names = line.split()
            if key in declarations:
                raise ValueError(f"duplicate .qc declaration: {key}")
            declarations[key] = names
            continue
        if line.upper() == "BEGIN":
            if body or ended or declarations.get(".v") != expected or declarations.get(".i") != expected or declarations.get(".o") != expected:
                raise ValueError("invalid .qc input/output declarations")
            body = True
        elif line.upper() == "END":
            if not body:
                raise ValueError("unexpected END in .qc output")
            body = False
            ended = True
        elif body:
            g, *w = line.split()
            if any(name not in expected for name in w):
                raise ValueError(f"unknown .qc wire: {line}")
            w = [int(x[1:]) for x in w]
            if g in ("tof", "cnot") and len(w) == 2:
                qc.cx(*w)
            elif g in ("tof", "X") and len(w) == 1:
                qc.x(*w)
            elif g == "Z" and len(w) == 3:
                qc.ccz(*w)
            elif g == "Z" and len(w) == 2:
                qc.cz(*w)
            elif g == "Y" and len(w) == 1:
                qc.y(*w)
            elif g in m and len(w) == 1:
                getattr(qc, m[g])(*w)
            else:
                raise ValueError(f"unsupported .qc gate: {line}")
        else:
            raise ValueError(f"unexpected .qc output: {line}")
    if not ended:
        raise ValueError("missing BEGIN/END in .qc output")
    return qc


def to_tfc(qc):
    """TOpt's .tfc accepts the same gate names but all wires are data inputs."""
    if qc.num_qubits > 100:
        raise RuntimeError("TOpt's .tfc reader supports at most 100 qubits")
    text = to_dotqc(qc)
    if any(len(line) >= 999 for line in text.splitlines()):
        raise RuntimeError("TOpt's .tfc reader supports lines shorter than 999 characters")
    return text


def from_topt_sqc(text, nq):
    """Read TOpt's output section; SQC gate indices are one-based, target first."""
    if text.count("Output circuit:") != 1 or text.count("Input operator distribution:") != 1:
        raise ValueError("TOpt output is missing circuit sections")
    section = text.split("Output circuit:", 1)[1].split("Input operator distribution:", 1)[0]
    lines = [line.strip() for line in section.splitlines() if line.strip()]
    if len(lines) < 5:
        raise ValueError("incomplete TOpt SQC header")
    header = {}
    for line, key in zip(lines[:5], ("n", "n_x", "n_y", "n_z", "m")):
        parts = line.split()
        if len(parts) != 2 or parts[0] != key or not parts[1].isdigit():
            raise ValueError(f"invalid TOpt SQC header: {line}")
        header[key] = int(parts[1])
    if (header["n"], header["n_x"], header["n_y"], header["n_z"]) != (nq, nq, 0, 0):
        raise ValueError("TOpt changed the data wires or introduced ancillas")
    if len(lines) - 5 > header["m"]:
        raise ValueError("TOpt output exceeds its declared gate capacity")
    qc = QuantumCircuit(nq)
    one = {"H": "h", "T": "t", "T'": "tdg", "S": "s", "S'": "sdg",
           "X": "x", "Y": "y", "Z": "z", "I": "id"}
    for line in lines[5:]:
        gate, *args = line.split()
        if not all(arg.isdigit() and 1 <= int(arg) <= nq for arg in args):
            raise ValueError(f"invalid TOpt gate arguments: {line}")
        wires = [int(arg) - 1 for arg in args]
        if gate in one and len(wires) == 1:
            getattr(qc, one[gate])(wires[0])
        elif gate == "CNOT" and len(wires) == 2 and wires[0] != wires[1]:
            qc.cx(wires[1], wires[0])
        else:
            raise ValueError(f"unsupported TOpt output gate: {line}")
    return qc


# ---------------------------------------------------------- optimizers ---
def check_optimizer_result(original, optimized, name):
    """Reject incorrect small results; exhaustive unitary checking is exponential."""
    if original.num_qubits <= 6 and not Operator(original).equiv(Operator(optimized)):
        raise RuntimeError(f"{name} produced a circuit that is not equivalent to its input")
    return optimized


def opt_qiskit(qc):
    return transpile(qc, basis_gates=BASIS, optimization_level=3, seed_transpiler=0)


def opt_pyzx(qc):
    import pyzx as zx
    from qiskit import qasm2
    c = zx.Circuit.from_qasm(qasm2.dumps(qc))
    c = zx.optimize.full_optimize(c.to_basic_gates())
    out = QuantumCircuit.from_qasm_str(c.to_qasm())
    return transpile(out, basis_gates=BASIS, optimization_level=0)


def opt_tpar(qc):
    binary = os.environ.get("TPAR_BIN", str(OPTIMIZER_BIN_DIR / "t-par"))
    # Upstream T-par can miscompile X gates. H Z H is exactly X.
    safe = QuantumCircuit(qc.num_qubits)
    for inst in qc.data:
        wires = [qc.find_bit(bit).index for bit in inst.qubits]
        if inst.operation.name == "x":
            safe.h(wires[0])
            safe.z(wires[0])
            safe.h(wires[0])
        else:
            safe.append(inst.operation, wires)
    result = subprocess.run([binary], input=to_dotqc(safe), capture_output=True, text=True)
    if result.returncode or "ERROR" in result.stderr:
        raise RuntimeError(f"T-par failed: {result.stderr or result.stdout}")
    try:
        out = to_clifford_t(from_dotqc(result.stdout, qc.num_qubits))
        return check_optimizer_result(qc, out, "T-par")
    except ValueError as exc:
        raise RuntimeError(f"invalid T-par output: {exc}") from exc


def opt_topt(qc):
    binary = os.environ.get("TOPT_BIN", str(OPTIMIZER_BIN_DIR / "TOpt"))
    with tempfile.TemporaryDirectory() as directory:
        src = Path(directory) / "input.tfc"
        out = Path(directory) / "output.sqc"
        src.write_text(to_tfc(qc), encoding="utf-8")
        result = subprocess.run([binary, "circuit", str(src), "-a", "todd",
                                 "-h", "0", "-o", str(out)],
                                cwd=directory, capture_output=True, text=True)
        if (result.returncode or not out.is_file()
                or "Number of LCL errors: 0" not in result.stdout
                or "Number of unknown gates = 0" not in result.stdout
                or "Number of unknown qubit labels = 0" not in result.stdout):
            raise RuntimeError(f"TOpt failed: {result.stderr or result.stdout}")
        try:
            optimized = to_clifford_t(from_topt_sqc(out.read_text(encoding="utf-8"), qc.num_qubits))
            return check_optimizer_result(qc, optimized, "TOpt")
        except ValueError as exc:
            raise RuntimeError(f"invalid TOpt output: {exc}") from exc


OPTIMIZERS = {"qiskit": opt_qiskit, "pyzx": opt_pyzx, "tpar": opt_tpar, "topt": opt_topt}


def latex_escape(value):
    replacements = {
        "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
        "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
        "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    }
    return "".join(replacements.get(c, c) for c in str(value))


def write_latex_table(path, results):
    """Write T-count results; optimizer statuses are not numeric measurements."""
    errors = []
    rows = [["Benchmark", "Method", "Controls", "Qubits", "Clean+", "Dirty+",
             "Borrowed", "Input", "Qiskit", "PyZX", "T-par", "T-OPT", "Input equiv."]]
    lines = [
        r"\begin{table}[ht]",
        r"\centering",
        r"\caption{T-counts before and after optimization. TOpt uses TODD with no Hadamard ancillas.}",
        r"\begin{tabular}{llrrrrrrrrrll}",
        r"\hline",
    ]
    for result in results:
        cells = [result["benchmark"], result["method"], result["max_controls"], result["qubits"],
                 result["ancillas"]["clean_added"], result["ancillas"]["dirty_added"],
                 result["ancillas"]["dirty_borrowed_peak"], result["counts"]["input"]]
        cells = [latex_escape(value) for value in cells]
        for name in OPTIMIZERS:
            value = result["counts"][name]
            if value == "failed":
                errors.append((result["benchmark"], result["method"], name,
                               result["errors"][name]))
                cells.append(r"\textbf{ERROR}\textsuperscript{" + str(len(errors)) + "}")
            else:
                cells.append(latex_escape(value))
        cells.append(latex_escape(result["equivalence"]))
        rows.append(cells)
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]) - 1)]
    for index, row in enumerate(rows):
        lines.append(" & ".join(
            [cell.ljust(width) for cell, width in zip(row[:-1], widths)] + [row[-1]]
        ) + r" \\")
        if index == 0:
            lines.append(r"\hline")
    lines.extend([
        r"\hline",
        r"\end{tabular}",
        r"\par\smallskip\footnotesize Unavailable: tool not installed; ERROR: optimizer failed or produced invalid output.",
    ])
    for number, (benchmark, method, name, message) in enumerate(errors, 1):
        detail = " ".join(message.split())
        if len(detail) > 240:
            detail = detail[:237] + "..."
        lines.append(
            r"\par\textsuperscript{" + str(number) + "} "
            + latex_escape(f"{benchmark} / {method} / {name}: {detail}")
        )
    lines.extend([
        r"\par Full error messages are printed to standard error.",
        r"Clean+ and Dirty+ are added qubits; Borrowed is the peak number of input wires outside each gate used as dirty workspace.",
        r"Added clean qubits must start in $\lvert 0\rangle$ and are restored after each MCT.",
        r"Controls is the maximum control count, including Toffolis within Fredkin and Peres gates.",
        r"Input equivalence is checked before optimization, only with \texttt{--check} and at most 10 qubits.",
        r"T-par and TOpt outputs are checked only for circuits of at most 6 qubits.",
        r"Qiskit and PyZX outputs are not independently checked for equivalence by this pipeline.",
        r"\end{table}",
    ])
    with open(path, "w", encoding="utf-8") as output:
        output.write("\n".join(lines) + "\n")


# ------------------------------------------------------------------ main ---
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="*")
    suites = ap.add_mutually_exclusive_group()
    suites.add_argument("--benchmark-suite", action="store_true",
                    help="run the 19 selected RevLib benchmarks (clones on first use)")
    suites.add_argument("--large-mct-suite", action="store_true",
                        help="run four RevLib benchmarks with 6 to 10 MCT controls")
    ap.add_argument("--benchmark-cache", type=Path, default=REPO_ROOT / "build" / "revlib-benchmarks",
                    help="location of the pinned benchmark mirror checkout")
    ap.add_argument("-o", "--outdir", default="out")
    ap.add_argument("--latex", help="LaTeX table path (default: OUTDIR/results.tex)")
    ap.add_argument("--methods", default="fig10,fig12,clean-rtof",
                    help="comma-separated: native, fig10 (alias fig9), fig12, chained-experimental, "
                         "iwz-exact, iwz-drawn-experimental, clean-rtof")
    ap.add_argument("--check", action="store_true",
                    help="verify equivalence to native MCX (<=10 qubits)")
    args = ap.parse_args()
    if (args.benchmark_suite or args.large_mct_suite) and args.files:
        ap.error("use a benchmark suite or explicit .real files, not both")
    if not (args.benchmark_suite or args.large_mct_suite or args.files):
        ap.error("provide .real files or select a benchmark suite")
    if args.benchmark_suite or args.large_mct_suite:
        try:
            names = LARGE_MCT_BENCHMARK_NAMES if args.large_mct_suite else BENCHMARK_NAMES
            args.files = benchmark_suite(args.benchmark_cache, names)
        except (OSError, ValueError, subprocess.CalledProcessError) as exc:
            ap.exit(1, f"error preparing benchmark suite: {exc}\n")
    methods = args.methods.split(",")
    if "chained-experimental" in methods:
        print("WARNING: chained-experimental is not an exact MCT under the "
              "documented interpretation; outputs may change the dirty ancilla "
              "and are for experiments only.", file=sys.stderr)
    if "iwz-drawn-experimental" in methods:
        print("WARNING: iwz-drawn-experimental repeats the gates without adjoints; "
              "it is not generally an exact MCT.", file=sys.stderr)
    os.makedirs(args.outdir, exist_ok=True)
    from qiskit import qasm2

    results = []
    for path in args.files:
        stem = os.path.splitext(os.path.basename(path))[0]
        _, gates = parse_real(path)
        max_controls = max((2 if kind == "p" else len(lines) - 1
                            for kind, lines in gates if kind in ("t", "f", "p")),
                           default=0)
        ref = None
        for method in methods:
            qc = real_to_qiskit(path, method)
            ancillas = ancilla_counts(path, method)
            equivalence = "not checked"
            if args.check and qc.num_qubits <= 10:
                nat = real_to_qiskit(path, "native")
                pad = QuantumCircuit(qc.num_qubits)
                pad.compose(nat, range(nat.num_qubits), inplace=True)
                if method == "clean-rtof":
                    columns = 1 << nat.num_qubits
                    actual = Operator(qc).data[:, :columns]
                    expected = Operator(pad).data[:, :columns]
                    overlap = np.vdot(expected, actual)
                    phase = overlap / abs(overlap) if abs(overlap) > 1e-12 else 0
                    ok = bool(np.allclose(actual, phase * expected, atol=1e-8))
                else:
                    ok = Operator(qc).equiv(Operator(pad))
                equivalence = "yes" if ok else "no"
                print(f"[{stem}/{method}] equivalent to native: {ok}")
            base = to_clifford_t(qc)
            (Path(args.outdir) / f"{stem}.{method}.qasm").write_text(
                qasm2.dumps(base), encoding="utf-8")
            row = {"input": t_count(base)}
            table_row = dict(row)
            errors = {}
            for name, fn in OPTIMIZERS.items():
                try:
                    res = fn(base)
                    (Path(args.outdir) / f"{stem}.{method}.{name}.qasm").write_text(
                        qasm2.dumps(res), encoding="utf-8")
                    row[name] = t_count(res)
                    table_row[name] = row[name]
                except (FileNotFoundError, RuntimeError, ImportError) as e:
                    table_row[name] = "failed" if isinstance(e, RuntimeError) else "unavailable"
                    if table_row[name] == "failed":
                        errors[name] = str(e)
                    row[name] = table_row[name]
                    print(f"[{stem}/{method}/{name}] {table_row[name]}: {e}", file=sys.stderr)
            print(f"[{stem}/{method}] qubits={qc.num_qubits} ancillas={ancillas} T-count: {row}")
            results.append({"benchmark": stem, "method": method,
                            "max_controls": max_controls, "qubits": qc.num_qubits, "counts": table_row,
                            "equivalence": equivalence, "ancillas": ancillas, "errors": errors})
    latex_path = args.latex or os.path.join(args.outdir, "results.tex")
    write_latex_table(latex_path, results)
    print(f"LaTeX table: {latex_path}")


if __name__ == "__main__":
    main()
