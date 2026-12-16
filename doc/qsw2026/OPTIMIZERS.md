# RevLib optimizer build and usage

The pipeline uses [T-par](https://github.com/meamy/t-par) and
[TOpt](https://github.com/Luke-Heyfron/TOpt) as external executables. Both
upstream projects use GPL-3.0 licenses; their sources and licenses remain in
the build directory. The script checks out pinned upstream revisions and
downloads checksum-verified Boost 1.83 headers into the build directory.

With Git, Make, g++, curl, tar, xz, and sha256sum available, build locally
without a system package manager or administrator privileges:

```sh
git clone https://github.com/ritsu-NGC/xagtdep.git
cd xagtdep
bash doc/qsw2026/build_optimizers.sh
```

For the Python pipeline, also use Python 3 with `venv` and `pip`:

```sh
python3 -m venv build/optimizer-venv
. build/optimizer-venv/bin/activate
python -m pip install qiskit pyzx
```

The script builds `build/optimizers/bin/t-par` and
`build/optimizers/bin/TOpt` without building the LLVM-based project. Pass a
different build directory as the first argument if desired. Set `JOBS` to
change the parallel build count. Existing modified upstream sources are not
overwritten. The first build downloads about 94 MB of Boost source; subsequent
builds reuse it.

```sh
python doc/qsw2026/revlib_pipeline.py circuit.real \
  --methods fig10,fig12,clean-rtof --check -o results
```

To run the 19 selected RevLib benchmarks:

```sh
python doc/qsw2026/revlib_pipeline.py --benchmark-suite \
  --methods fig10,fig12,clean-rtof --check -o results
```

For wider MCTs, run the separate four-circuit suite:

```sh
python doc/qsw2026/revlib_pipeline.py --large-mct-suite --check -o results-large
```

It selects `sqn_258`, `sqrt8_260`, `root_255`, and `cycle10_2_110`,
with maximum control counts of 6, 7, 8, and 10 respectively. The same pinned
mirror and cache-integrity checks apply. The
[large-MCT comparison](revlib-large-mct-comparison.tex) reports a T-par
failure on `sqrt8_260` / `fig10`: the executable reported heap corruption
and failed again when retried. Other optimizer calls returned results.
Only one of these 12 input circuits was small enough for exhaustive
pre-optimization checking; none of their optimized outputs were exhaustively
checked by the pipeline. The test suite also spot-checks an isolated
10-control MCT on a random state for all three decompositions.

On first use this clones [Real2QASM's RevLib mirror](https://github.com/elsa-lab/Real2QASM)
at commit `69076153a637cb9a9f5044db6179817208c834f6` into
`build/revlib-benchmarks`, including its `LICENSE`; review and follow those
terms. Subsequent runs reuse the checkout and verify its revision and the
selected files. A modified or incomplete checkout produces an error; it is not
overwritten. Set `--benchmark-cache PATH` to use a different checkout.
The benchmark files themselves are not checked into xagtdep.

The suite covers `3_17_13`, `4_49_16`, `4gt10-v1_81`, `4mod5-v1_22`,
`4mod7-v0_94`, `alu-v0_26`, `decod24-v0_38`, `ham3_102`, `ham7_104`,
`hwb4_52`, `hwb5_55`, `hwb6_58`, `mini-alu_167`, `mod5adder_127`,
`rd32-v0_66`, `rd53_138`, `sym6_145`, `majority_239`, and `mod8-10_177`.
All wires, including RevLib constant inputs, are treated as unknown
inputs. Use explicit `.real` paths instead of `--benchmark-suite` for other
benchmarks.

`fig10` (also available as `fig9` for compatibility) implements the
dirty-ancilla chain, with relative-phase Toffolis on its intermediate wires
and exact Toffolis on the output. `fig12` splits the controls across four
MCTs, using the other controls as dirty workspace, and decomposes those MCTs
using the same chain. It needs at most one external dirty workspace wire per
gate. `clean-rtof` implements `fig-clean-mct-decomp`: it uses RTOFs to
compute the chain, an exact Toffoli on the output, and inverse RTOFs to
uncompute. It adds a reusable pool of zero-initialized ancillas (at most
`controls - 2` for an MCT). The
`iwz-exact` method adds at most one dirty qubit when no input wire can be
borrowed; it reuses available inputs as dirty workspace, including controls
inside its subcircuits. The table reports added clean and dirty qubits and the
peak number of input wires outside each top-level gate borrowed as dirty
workspace; controls used internally as workspace are not counted. Additional input
wires marked constant by RevLib are still treated as unknown, not clean.
The Controls column reports the greatest number of controls on any MCT, or
on the Toffoli produced when decomposing a Fredkin or Peres gate. Ancilla
counts are peak allocations reused across gates, not sums across MCTs.
For clean ancillas, `--check` compares only the subspace where those added
qubits start at zero and verifies that they return to zero.

For larger inner F gates, `iwz-exact` uses a different, exact relative-phase
construction rather than the paper's unverified recursive figure. It therefore
does not establish the performance of that literal figure.

The [comparison table](revlib-comparison.tex) contains results for both methods
on all 19 inputs. It was generated with Qiskit 2.6.2, PyZX 0.10.8, NumPy 2.5.5,
and the optimizer revisions pinned by the build script. All 38 inputs passed
the pre-optimization equivalence check. Separately, each of the 152 optimized
circuits was compared to its input on one deterministic random full-register
state (seed 2026); all passed. This spot check is not a proof of equivalence.

The [three-figure comparison](revlib-figures-comparison.tex) uses `fig10`,
`fig12`, and `clean-rtof` on all 19 inputs with the same tool versions.
All 57 pre-optimization circuits passed the equivalence check, and one
deterministic random full-register state (seed 2026) matched for each of the
228 optimized circuits. The latter is a spot check, not a proof.

The pipeline writes optimized QASM files and `results/results.tex`. The
optimizers independently receive each unoptimized Clifford+T circuit, not each
other's output. A missing executable is reported as unavailable; a nonzero
exit, reported upstream error, unsupported output, or failed small-circuit
equivalence check is marked **ERROR** rather than a T-count. Numbered table
notes identify each failed configuration and summarize its error; the full
diagnostic is printed to standard error.

The binary locations can be overridden with `TPAR_BIN` and `TOPT_BIN`. `TOPT_BIN`
replaces the former `TOPT_CMD` Feynman hook. For
example, after `bash doc/qsw2026/build_optimizers.sh /tmp/xagtdep-tools`:

```sh
TPAR_BIN=/tmp/xagtdep-tools/bin/t-par TOPT_BIN=/tmp/xagtdep-tools/bin/TOpt \
  python doc/qsw2026/revlib_pipeline.py circuit.real -o results
```

T-par receives `.qc` on standard input, with every wire declared as an input
and no added ancillas. The adapter rewrites X as H-Z-H because the pinned
upstream T-par can miscompile circuits containing X. TOpt receives `.tfc` and
returns `.sqc`; it uses TODD with `-h 0`, and all qubits are data inputs.
Added ancillas or postselection in output are rejected. TOpt can fail on
some inputs, including empty circuits; such failures are reported.

Both adapters check equivalence up to global phase for circuits with at most
six qubits; the pipeline does not check larger outputs. Qiskit and PyZX outputs
are not independently checked by the pipeline. The `--check` option separately
compares the pre-optimization circuit with the original on at most ten qubits.
Experimental decompositions can change the input circuit's meaning.

Run the adapter tests, including integration tests when binaries are built:

```sh
python -m unittest discover -s doc/qsw2026 -p 'test_revlib_optimizers.py'
```
