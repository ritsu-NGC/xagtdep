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
  --methods fig9,fig12,iwz-exact --check -o results
```

The pipeline writes optimized QASM files and `results/results.tex`. The
optimizers independently receive each unoptimized Clifford+T circuit, not each
other's output. A missing executable is reported as unavailable; a nonzero
exit, reported upstream error, unsupported output, or failed small-circuit
equivalence check is reported as a failure rather than a T-count.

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
six qubits; larger outputs are **not verified**. The `--check` option separately
compares the pre-optimization circuit with the original on at most ten qubits.
Experimental decompositions can change the input circuit's meaning.

Run the adapter tests, including integration tests when binaries are built:

```sh
python -m unittest discover -s doc/qsw2026 -p 'test_revlib_optimizers.py'
```
