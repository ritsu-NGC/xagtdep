import os
import random
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator, Statevector

import revlib_pipeline as pipeline


class BenchmarkSuiteTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        root = Path(self.temporary.name)
        self.source = root / "source"
        self.source.mkdir()
        subprocess.run(["git", "init", "-q", str(self.source)], check=True)
        (self.source / "LICENSE").write_text("Example license\n")
        (self.source / "source").mkdir()
        for name in pipeline.BENCHMARK_NAMES + pipeline.LARGE_MCT_BENCHMARK_NAMES:
            (self.source / "source" / f"{name}.real").write_text(
                ".variables a b\n.begin\nt2 a b\n.end\n")
        subprocess.run(["git", "-C", str(self.source), "add", "."], check=True)
        subprocess.run(["git", "-C", str(self.source), "-c", "user.name=Test",
                        "-c", "user.email=test@example.com", "commit", "-qm", "fixtures"],
                       check=True)
        self.revision = subprocess.check_output(
            ["git", "-C", str(self.source), "rev-parse", "HEAD"], text=True).strip()
        self.cache = root / "cache"
        self.repo_patch = patch.object(pipeline, "BENCHMARK_REPO", str(self.source))
        self.rev_patch = patch.object(pipeline, "BENCHMARK_REVISION", self.revision)
        self.repo_patch.start()
        self.rev_patch.start()
        self.addCleanup(self.repo_patch.stop)
        self.addCleanup(self.rev_patch.stop)

    def test_first_clone_and_offline_reuse(self):
        first = pipeline.benchmark_suite(self.cache)
        self.assertEqual(len(first), 19)
        self.assertTrue((self.cache / "LICENSE").is_file())
        with patch.object(pipeline, "BENCHMARK_REPO", "/nonexistent"):
            self.assertEqual(first, pipeline.benchmark_suite(self.cache))

    def test_missing_or_modified_files_are_rejected(self):
        files = pipeline.benchmark_suite(self.cache)
        files[0].write_text("modified\n")
        with self.assertRaisesRegex(ValueError, "modified"):
            pipeline.benchmark_suite(self.cache)
        files[0].unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            pipeline.benchmark_suite(self.cache)

    def test_large_suite_selection_and_cache_integrity(self):
        files = pipeline.benchmark_suite(self.cache, pipeline.LARGE_MCT_BENCHMARK_NAMES)
        self.assertEqual([path.stem for path in files], list(pipeline.LARGE_MCT_BENCHMARK_NAMES))
        files[0].write_text("modified\n")
        with self.assertRaisesRegex(ValueError, "modified"):
            pipeline.benchmark_suite(self.cache, pipeline.LARGE_MCT_BENCHMARK_NAMES)

    def test_non_checkout_directory_is_not_overwritten(self):
        self.cache.mkdir()
        sentinel = self.cache / "keep"
        sentinel.write_text("untouched")
        with self.assertRaises(subprocess.CalledProcessError):
            pipeline.benchmark_suite(self.cache)
        self.assertEqual(sentinel.read_text(), "untouched")


class FormatTests(unittest.TestCase):
    def test_pipeline_reports_optimizer_errors_in_table(self):
        def fail(_):
            raise RuntimeError("bad_gate & corrupted memory\nsecond line")

        def unavailable(_):
            raise FileNotFoundError("missing tool")

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.real"
            path.write_text(".variables a b\n.begin\nt2 a b\n.end\n")
            optimizers = {"qiskit": lambda circuit: circuit, "pyzx": unavailable,
                          "tpar": fail, "topt": lambda circuit: circuit}
            with patch.object(pipeline, "OPTIMIZERS", optimizers), \
                 patch.object(sys, "argv", ["revlib_pipeline.py", str(path),
                                             "--methods", "fig10", "-o", directory]):
                pipeline.main()
            table = (Path(directory) / "results.tex").read_text()
            self.assertRegex(table, r"unavailable\s+& \\textbf\{ERROR\}\\textsuperscript\{1\}\s+& 0")
            self.assertIn(r"example / fig10 / tpar: bad\_gate \& corrupted memory second line", table)
            rows = [line for line in table.splitlines() if line.endswith(r"\\")]
            self.assertEqual(len(rows), 2)
            self.assertEqual([m.start() for m in re.finditer(r"(?<!\\)&", rows[0])],
                             [m.start() for m in re.finditer(r"(?<!\\)&", rows[1])])

    def test_dotqc_preserves_all_unknown_inputs(self):
        circuit = QuantumCircuit(3)
        circuit.cx(0, 2)
        circuit.tdg(1)
        serialized = pipeline.to_dotqc(circuit)
        self.assertIn(".i q0 q1 q2", serialized)
        self.assertTrue(Operator(circuit).equiv(Operator(pipeline.from_dotqc(serialized, 3))))

    def test_dotqc_rejects_missing_body_and_added_ancilla(self):
        for text in ("", ".v q0 q1\n.i q0\n.o q0\nBEGIN\nEND\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                pipeline.from_dotqc(text, 1)

    def test_sqc_reverses_cnot_arguments(self):
        text = ("Output circuit:\nn 2\nn_x 2\nn_y 0\nn_z 0\nm 2\n"
                "CNOT 2 1\nT' 2\n\nInput operator distribution:\n")
        expected = QuantumCircuit(2)
        expected.cx(0, 1)
        expected.tdg(1)
        self.assertTrue(Operator(expected).equiv(Operator(pipeline.from_topt_sqc(text, 2))))

    def test_sqc_rejects_ancillas_postselection_and_truncation(self):
        for text in (
            "Output circuit:\nn 2\nn_x 1\nn_y 0\nn_z 1\nm 0\nInput operator distribution:",
            "Output circuit:\nn 1\nn_x 1\nn_y 0\nn_z 0\nm 1\nM 1\nInput operator distribution:",
            "Output circuit:\nn 1\n",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                pipeline.from_topt_sqc(text, 1)

    def test_topt_rejects_unsupported_input_width(self):
        with self.assertRaisesRegex(RuntimeError, "at most 100"):
            pipeline.to_tfc(QuantumCircuit(101))

    def test_inequivalent_small_output_is_rejected(self):
        original = QuantumCircuit(2)
        optimized = QuantumCircuit(2)
        optimized.x(0)
        with self.assertRaisesRegex(RuntimeError, "not equivalent"):
            pipeline.check_optimizer_result(original, optimized, "optimizer")


class CleanRtofTests(unittest.TestCase):
    def test_clean_chain_matches_mct_and_restores_ancillas(self):
        import numpy as np
        for controls in range(3, 6):
            with self.subTest(controls=controls):
                n = controls + 1
                circuit = QuantumCircuit(n + controls - 2)
                pipeline.mct_clean_rtof(circuit, list(range(controls)), controls,
                                       list(range(n, circuit.num_qubits)))
                expected = QuantumCircuit(circuit.num_qubits)
                expected.mcx(list(range(controls)), controls)
                columns = 1 << n
                self.assertTrue(np.allclose(Operator(circuit).data[:, :columns],
                                            Operator(expected).data[:, :columns]))
                self.assertEqual(pipeline.t_count(pipeline.to_clifford_t(circuit)),
                                 8 * (controls - 2) + 7)

    def test_reuses_clean_workspace_across_gates(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reuse.real"
            path.write_text(".variables a b c d e\n.begin\n"
                            "t5 a b c d e\nt4 e -b c d\n.end\n")
            circuit = pipeline.real_to_qiskit(path, "clean-rtof")
            self.assertEqual(circuit.num_qubits, 7)
            self.assertEqual(pipeline.ancilla_counts(path, "clean-rtof"),
                             {"clean_added": 2, "dirty_added": 0, "dirty_borrowed_peak": 0})
            run = subprocess.run(
                [sys.executable, pipeline.__file__, str(path), "--methods", "clean-rtof",
                 "--check", "-o", directory], capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("equivalent to native: True", run.stdout)
            self.assertRegex((Path(directory) / "results.tex").read_text(),
                             r"Clean\+\s+& Dirty\+\s+& Borrowed")

    def test_dirty_counts_distinguish_added_and_borrowed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "dirty.real"
            path.write_text(".variables a b c d e\n.begin\nt4 a b c d\n.end\n")
            self.assertEqual(pipeline.ancilla_counts(path, "iwz-exact"),
                             {"clean_added": 0, "dirty_added": 0, "dirty_borrowed_peak": 1})
            path.write_text(".variables a b c d\n.begin\nt4 a b c d\n.end\n")
            self.assertEqual(pipeline.ancilla_counts(path, "iwz-exact"),
                             {"clean_added": 0, "dirty_added": 1, "dirty_borrowed_peak": 0})

    def test_controlled_fredkin_and_peres_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "gates.real"
            path.write_text(".variables a b c d e\n.begin\n"
                            "f4 a b c d\np3 a b e\n.end\n")
            for method in ("iwz-exact", "clean-rtof"):
                with self.subTest(method=method):
                    circuit = pipeline.real_to_qiskit(path, method)
                    reference = pipeline.real_to_qiskit(path, "native")
                    padded = QuantumCircuit(circuit.num_qubits)
                    padded.compose(reference, range(reference.num_qubits), inplace=True)
                    if method == "iwz-exact":
                        self.assertTrue(Operator(circuit).equiv(Operator(padded)))
                        self.assertEqual(pipeline.ancilla_counts(path, method)["dirty_borrowed_peak"], 1)
                    else:
                        import numpy as np
                        columns = 1 << reference.num_qubits
                        self.assertTrue(np.allclose(Operator(circuit).data[:, :columns],
                                                    Operator(padded).data[:, :columns]))
                        self.assertEqual(pipeline.ancilla_counts(path, method)["clean_added"], 1)


class DirtyMctTests(unittest.TestCase):
    def test_fig10_and_fig12_restore_arbitrary_dirty_workspace(self):
        for controls in range(3, 6):
            for method in ("fig10", "fig12"):
                with self.subTest(controls=controls, method=method):
                    extra = controls - 2 if method == "fig10" else 1
                    circuit = QuantumCircuit(controls + 1 + extra)
                    pipeline.apply_mct(circuit, list(range(controls)), controls, method,
                                       list(range(controls + 1, circuit.num_qubits)))
                    expected = QuantumCircuit(circuit.num_qubits)
                    expected.mcx(list(range(controls)), controls)
                    self.assertTrue(Operator(circuit).equiv(Operator(expected)))
                    if method == "fig10":
                        self.assertEqual(circuit.count_ops().get("ccx", 0), 2)
                        self.assertEqual(circuit.count_ops().get("rccx", 0),
                                         4 * controls - 10)
                        self.assertEqual(pipeline.t_count(pipeline.to_clifford_t(circuit)),
                                         16 * controls - 26)

    def test_fig9_alias_matches_fig10_and_reuses_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "reuse.real"
            path.write_text(".variables a b c d e\n.begin\n"
                            "t5 a b c d e\nt4 a b c d\n.end\n")
            for method in ("fig9", "fig10"):
                circuit = pipeline.real_to_qiskit(path, method)
                self.assertEqual(circuit.num_qubits, 7)
                self.assertEqual(pipeline.ancilla_counts(path, method),
                                 {"clean_added": 0, "dirty_added": 2, "dirty_borrowed_peak": 1})
            self.assertTrue(Operator(pipeline.real_to_qiskit(path, "fig9")).equiv(
                Operator(pipeline.real_to_qiskit(path, "fig10"))))

    def test_ten_control_mct_on_random_state(self):
        import numpy as np
        rng = np.random.default_rng(2026)
        controls = 10
        for method in ("fig10", "fig12", "clean-rtof"):
            with self.subTest(method=method):
                extra = 1 if method == "fig12" else controls - 2
                circuit = QuantumCircuit(controls + 1 + extra)
                pipeline.apply_mct(circuit, list(range(controls)), controls, method,
                                   list(range(controls + 1, circuit.num_qubits)))
                count = 1 << circuit.num_qubits
                active = 1 << (controls + 1) if method == "clean-rtof" else count
                data = np.zeros(count, dtype=complex)
                data[:active] = rng.normal(size=active) + 1j * rng.normal(size=active)
                data /= np.linalg.norm(data)
                indices = np.arange(count, dtype=np.int64)
                selected = (indices & ((1 << controls) - 1)) == (1 << controls) - 1
                indices[selected] ^= 1 << controls
                self.assertTrue(Statevector(data[indices]).equiv(
                    Statevector(data).evolve(circuit), atol=1e-8, rtol=1e-8))


def binary_available(name, default):
    return Path(os.environ.get(name, str(pipeline.OPTIMIZER_BIN_DIR / default))).is_file()


class IntegrationTests(unittest.TestCase):
    def circuits(self):
        circuit = QuantumCircuit(3)
        circuit.ccx(0, 1, 2)
        yield pipeline.to_clifford_t(circuit)
        circuit = QuantumCircuit(5)
        pipeline.mct_iwz(circuit, [0, 1, 2], 3, 4, uncompute=True)
        yield pipeline.to_clifford_t(circuit)
        rng = random.Random(703)
        for _ in range(12):
            circuit = QuantumCircuit(3)
            for _ in range(12):
                gate = rng.choice(("h", "x", "z", "s", "sdg", "t", "tdg", "cx"))
                qubits = rng.sample(range(3), 2) if gate == "cx" else [rng.randrange(3)]
                getattr(circuit, gate)(*qubits)
            yield circuit

    @unittest.skipUnless(binary_available("TPAR_BIN", "t-par"), "T-par not built")
    def test_tpar_equivalence(self):
        for index, circuit in enumerate(self.circuits()):
            with self.subTest(index=index):
                self.assertTrue(Operator(circuit).equiv(Operator(pipeline.opt_tpar(circuit))))

    @unittest.skipUnless(binary_available("TOPT_BIN", "TOpt"), "TOpt not built")
    def test_topt_equivalence(self):
        for index, circuit in enumerate(self.circuits()):
            with self.subTest(index=index):
                self.assertTrue(Operator(circuit).equiv(Operator(pipeline.opt_topt(circuit))))

    @unittest.skipUnless(binary_available("TPAR_BIN", "t-par"), "T-par not built")
    @unittest.skipUnless(binary_available("TOPT_BIN", "TOpt"), "TOpt not built")
    def test_pipeline_writes_both_results(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "example.real"
            source.write_text(".variables a b c d\n.begin\nt4 a -b c d\n.end\n")
            output = root / "results"
            run = subprocess.run(
                [sys.executable, pipeline.__file__, str(source),
                 "--methods", "fig10,fig12,clean-rtof",
                 "--check", "-o", str(output)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            for method in ("fig10", "fig12", "clean-rtof"):
                self.assertIn(f"[example/{method}] equivalent to native: True", run.stdout)
                self.assertTrue((output / f"example.{method}.tpar.qasm").is_file())
                self.assertTrue((output / f"example.{method}.topt.qasm").is_file())
            table = (output / "results.tex").read_text()
            self.assertRegex(table, r"Controls\s+& Qubits")
            self.assertRegex(table, r"example\s+& fig10\s+& 3\s+&")
            self.assertNotIn("unavailable", table.split(r"\end{tabular}")[0])
            self.assertNotIn("failed", table.split(r"\end{tabular}")[0])


if __name__ == "__main__":
    unittest.main()
