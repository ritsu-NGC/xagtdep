import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator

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
        for name in pipeline.BENCHMARK_NAMES:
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
        self.assertEqual(len(first), 20)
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

    def test_non_checkout_directory_is_not_overwritten(self):
        self.cache.mkdir()
        sentinel = self.cache / "keep"
        sentinel.write_text("untouched")
        with self.assertRaises(subprocess.CalledProcessError):
            pipeline.benchmark_suite(self.cache)
        self.assertEqual(sentinel.read_text(), "untouched")


class FormatTests(unittest.TestCase):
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
                [sys.executable, pipeline.__file__, str(source), "--methods", "iwz-exact",
                 "--check", "-o", str(output)],
                capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("equivalent to native: True", run.stdout)
            self.assertTrue((output / "example.iwz-exact.tpar.qasm").is_file())
            self.assertTrue((output / "example.iwz-exact.topt.qasm").is_file())
            table = (output / "results.tex").read_text()
            self.assertNotIn("unavailable", table.split(r"\end{tabular}")[0])
            self.assertNotIn("failed", table.split(r"\end{tabular}")[0])


if __name__ == "__main__":
    unittest.main()
