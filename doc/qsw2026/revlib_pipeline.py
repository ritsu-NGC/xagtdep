#!/usr/bin/env python3
"""RevLib .real -> Qiskit -> MCT replacement -> pyzx / T-par / Qiskit / T-OPT.

MCT replacement methods (one output circuit per method):
  native : Qiskit's own MCX (baseline)
  fig9   : dirty-ancilla chain (Fig 9/10 style). Intermediate AND gadgets are
           relative-phase Toffolis (RTOF, 4 T each) and the gates touching the
           target are exact, so the relative phases cancel.
  fig12  : single dirty ancilla construction g0,g1,g2=g0,g3=g1 (Fig 12). The
           inputs are split in halves; each half is the dirty-ancilla pool of
           the other half's fig9 chain.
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
  # Writes a LaTeX T-count table to out/results.tex; override with --latex.
Environment (external tools, optional; a stage is skipped if not found):
  TPAR_BIN   path to Amy's t-par binary             (default: t-par)
  TOPT_CMD   command template for T-OPT, {in} {out} (default: feynopt -O3 {in})
"""
import argparse, os, re, shlex, subprocess, sys, tempfile
from qiskit import QuantumCircuit, transpile
from qiskit.quantum_info import Operator

BASIS = ["h", "t", "tdg", "s", "sdg", "x", "z", "cx"]


# ---------------------------------------------------------------- RevLib ---
def parse_real(path):
    """Returns (variables, gates); gate = (kind, [(var, positive)...])."""
    vars_, gates, body = [], [], False
    for raw in open(path):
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
    qc.h(anc)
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
    mct_single_ancilla(qc, ctrls, anc, target)
    qc.h(anc)


def apply_mct(qc, ctrls, tgt, method, spare):
    """spare: wires not in ctrls/tgt (all treated as dirty)."""
    if method == "native" or len(ctrls) < 3:
        if len(ctrls) < 3:
            mct_chain(qc, ctrls, tgt, [])
        else:
            qc.mcx(ctrls, tgt)
    elif method == "fig9":
        mct_chain(qc, ctrls, tgt, spare)
    elif method == "fig12":
        mct_single_ancilla(qc, ctrls, tgt, spare[0])
    elif method == "chained-experimental":
        mct_chained_experimental(qc, ctrls, tgt, spare[0])
    elif method in ("iwz-exact", "iwz-drawn-experimental"):
        mct_iwz(qc, ctrls, tgt, spare[0], uncompute=(method == "iwz-exact"))
    else:
        raise ValueError(method)


def extra_wires_needed(gates, nvars, method):
    need = 0
    for kind, lines in gates:
        k = len(lines) - (1 if kind == "t" else 2 if kind == "f" else 0)
        used = len(lines) + (1 if kind == "f" else 0)
        if kind == "f":
            k += 1  # fredkin's inner MCT has one extra control
        free = nvars - len(lines)
        if method == "fig9" and k >= 3:
            need = max(need, k - 2 - free)
        if method in ("fig12", "chained-experimental", "iwz-exact",
                      "iwz-drawn-experimental") and k >= 3:
            need = max(need, 1 - free)
    return max(need, 0)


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
    for line in text.splitlines():
        line = line.strip()
        if line.upper() == "BEGIN":
            body = True
        elif line.upper() == "END":
            body = False
        elif body and line and not line.startswith("#"):
            g, *w = line.split()
            w = [int(x.lstrip("q")) for x in w]
            if g in ("tof", "cnot") and len(w) == 2:
                qc.cx(*w)
            elif g in ("tof", "X") and len(w) == 1:
                qc.x(*w)
            elif g in m:
                getattr(qc, m[g])(*w)
            elif g == "Z" and len(w) == 3:
                qc.ccz(*w)
            else:
                raise ValueError(f"unsupported .qc gate: {line}")
    return qc


# ---------------------------------------------------------- optimizers ---
def opt_qiskit(qc):
    return transpile(qc, basis_gates=BASIS, optimization_level=3)


def opt_pyzx(qc):
    import pyzx as zx
    from qiskit import qasm2
    c = zx.Circuit.from_qasm(qasm2.dumps(qc))
    c = zx.optimize.full_optimize(c.to_basic_gates())
    out = QuantumCircuit.from_qasm_str(c.to_qasm())
    return transpile(out, basis_gates=BASIS, optimization_level=0)


def run_dotqc_tool(cmd_args, qc, stdin=False):
    text = to_dotqc(qc)
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "in.qc")
        open(src, "w").write(text)
        if stdin:
            res = subprocess.run(cmd_args, stdin=open(src), capture_output=True, text=True)
        else:
            res = subprocess.run([a.replace("{in}", src) for a in cmd_args],
                                 capture_output=True, text=True)
    if res.returncode:
        raise RuntimeError(res.stderr or res.stdout)
    return from_dotqc(res.stdout, qc.num_qubits)


def opt_tpar(qc):
    return run_dotqc_tool([os.environ.get("TPAR_BIN", "t-par")], qc, stdin=True)


def opt_topt(qc):
    cmd = shlex.split(os.environ.get("TOPT_CMD", "feynopt -O3 {in}"))
    return run_dotqc_tool(cmd, qc)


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
    lines = [
        r"\begin{table}[ht]",
        r"\centering",
        r"\caption{T-counts before and after optimization. T-OPT defaults to Feynman \texttt{-O3}.}",
        r"\begin{tabular}{llrrrrrll}",
        r"\hline",
        r"Benchmark & Method & Qubits & Input & Qiskit & PyZX & T-par & T-OPT & Input equiv. \\",
        r"\hline",
    ]
    for result in results:
        cells = [result["benchmark"], result["method"], result["qubits"],
                 result["counts"]["input"]]
        cells.extend(result["counts"][name] for name in OPTIMIZERS)
        cells.append(result["equivalence"])
        lines.append(" & ".join(latex_escape(value) for value in cells) + r" \\")
    lines.extend([
        r"\hline",
        r"\end{tabular}",
        r"\par\smallskip\footnotesize Unavailable: tool not installed; failed: optimizer reported an error.",
        r"Input equivalence is checked before optimization, only with \texttt{--check} and at most 10 qubits.",
        r"\end{table}",
    ])
    with open(path, "w", encoding="utf-8") as output:
        output.write("\n".join(lines) + "\n")


# ------------------------------------------------------------------ main ---
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+")
    ap.add_argument("-o", "--outdir", default="out")
    ap.add_argument("--latex", help="LaTeX table path (default: OUTDIR/results.tex)")
    ap.add_argument("--methods", default="native,fig9,fig12",
                    help="comma-separated: native, fig9, fig12, chained-experimental, "
                         "iwz-exact, iwz-drawn-experimental")
    ap.add_argument("--check", action="store_true",
                    help="verify equivalence to native MCX (<=10 qubits)")
    args = ap.parse_args()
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
        ref = None
        for method in methods:
            qc = real_to_qiskit(path, method)
            equivalence = "not checked"
            if args.check and qc.num_qubits <= 10:
                nat = real_to_qiskit(path, "native")
                pad = QuantumCircuit(qc.num_qubits)
                pad.compose(nat, range(nat.num_qubits), inplace=True)
                ok = Operator(qc).equiv(Operator(pad))
                equivalence = "yes" if ok else "no"
                print(f"[{stem}/{method}] equivalent to native: {ok}")
            base = to_clifford_t(qc)
            open(f"{args.outdir}/{stem}.{method}.qasm", "w").write(qasm2.dumps(base))
            row = {"input": t_count(base)}
            table_row = dict(row)
            for name, fn in OPTIMIZERS.items():
                try:
                    res = fn(base)
                    open(f"{args.outdir}/{stem}.{method}.{name}.qasm", "w").write(qasm2.dumps(res))
                    row[name] = t_count(res)
                    table_row[name] = row[name]
                except (FileNotFoundError, RuntimeError, ImportError) as e:
                    row[name] = f"skipped ({str(e).splitlines()[0][:40] if str(e) else type(e).__name__})"
                    table_row[name] = "failed" if isinstance(e, RuntimeError) else "unavailable"
            print(f"[{stem}/{method}] qubits={qc.num_qubits} T-count: {row}")
            results.append({"benchmark": stem, "method": method,
                            "qubits": qc.num_qubits, "counts": table_row,
                            "equivalence": equivalence})
    latex_path = args.latex or os.path.join(args.outdir, "results.tex")
    write_latex_table(latex_path, results)
    print(f"LaTeX table: {latex_path}")


if __name__ == "__main__":
    main()
