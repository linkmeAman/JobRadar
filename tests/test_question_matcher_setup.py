"""Offline tests for question matcher setup, download verification, and isolation."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SETUP_SH = REPO / "tools/question_matcher/setup.sh"
TRAIN_PY = REPO / "tools/question_matcher/train.py"


def _load_train():
    onnx_q = types.ModuleType("onnxruntime.quantization")
    onnx_q.quantize_dynamic = lambda src, dst: Path(dst).write_bytes(
        Path(src).read_bytes()
    )
    onnx_mod = types.ModuleType("onnxruntime")
    onnx_mod.quantization = onnx_q
    torch_mod = types.ModuleType("torch")
    torch_mod.long = object()
    torch_mod.nn = types.SimpleNamespace(Module=object)
    torch_mod.ones = lambda *args, **kwargs: object()
    torch_mod.onnx = types.SimpleNamespace(
        export=lambda model, args, target, **kwargs: Path(target).write_bytes(b"onnx")
    )
    predict_mod = types.ModuleType("predict")
    predict_mod.Matcher = object
    transformers_mod = types.ModuleType("transformers")
    transformers_mod.AutoModel = object
    transformers_mod.AutoTokenizer = object
    stubs = {
        "numpy": types.ModuleType("numpy"),
        "torch": torch_mod,
        "onnxruntime": onnx_mod,
        "onnxruntime.quantization": onnx_q,
        "predict": predict_mod,
        "transformers": transformers_mod,
    }
    spec = importlib.util.spec_from_file_location("qm_train_under_test", TRAIN_PY)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


def _make_fake_python(path: Path, body: str) -> None:
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _setup_sandbox(root: Path, python_body: str) -> tuple[Path, Path]:
    here = root / "tools/question_matcher"
    here.mkdir(parents=True)
    script = here / "setup.sh"
    shutil.copy2(SETUP_SH, script)
    (here / "requirements-run.txt").write_text("", encoding="utf-8")
    (here / "requirements-train.txt").write_text("", encoding="utf-8")
    (here / "train.py").write_text("", encoding="utf-8")
    (here / "predict.py").write_text("", encoding="utf-8")
    home = root / "data/question-matcher"
    (home / "venv").mkdir(parents=True)
    (home / "venv/sentinel").write_text("old-venv", encoding="utf-8")
    (home / "model").mkdir(parents=True)
    (home / "model/sentinel").write_text("old-model", encoding="utf-8")
    fake_py = root / "fake_python.sh"
    _make_fake_python(fake_py, python_body)
    return script, fake_py


class QuestionMatcherSetupTests(unittest.TestCase):
    def test_base_model_rejects_unpinned_and_verifies_before_replace(self) -> None:
        train = _load_train()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "base"
            urlopen = mock.Mock(side_effect=AssertionError("Must not download"))
            with (
                mock.patch.object(train, "FILES", {"config.json": ""}),
                mock.patch.object(train.urllib.request, "urlopen", urlopen),
            ):
                with self.assertRaises(SystemExit) as ctx:
                    train.base_model(folder)
            self.assertIn("no pinned sha256", str(ctx.exception))
            urlopen.assert_not_called()

            good = hashlib.sha256(b"good").hexdigest()
            replaced = []
            orig_replace = Path.replace

            def record_replace(path_self: Path, target: Path) -> Path:
                replaced.append((path_self.name, target.name))
                return orig_replace(path_self, target)

            with (
                mock.patch.object(train, "FILES", {"model.safetensors": good}),
                mock.patch.object(
                    train.urllib.request,
                    "urlopen",
                    lambda *args, **kwargs: io.BytesIO(b"wrong"),
                ),
                mock.patch.object(Path, "replace", record_replace),
            ):
                with self.assertRaises(SystemExit):
                    train.base_model(folder)
            self.assertEqual(replaced, [])
            self.assertFalse((folder / "model.safetensors").exists())
            self.assertEqual(list(folder.iterdir()), [])

    def test_setup_preserves_existing_venv_and_model_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = f"""
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  shift 2
  [ "$1" = "--clear" ] && shift
  mkdir -p "$1/bin"
  ln -sf "{root / "fake_python.sh"}" "$1/bin/python"
  exit 0
fi
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  exit 1
fi
exit 0
"""
            script, fake_py = _setup_sandbox(root, body)
            env = {**os.environ, "PYTHON": str(fake_py)}
            result = subprocess.run(
                ["bash", str(script)], env=env, capture_output=True, text=True
            )
            home = root / "data/question-matcher"
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((home / "venv/sentinel").read_text(), "old-venv")
            self.assertEqual((home / "model/sentinel").read_text(), "old-model")
            self.assertFalse((home / "venv.new").exists())
            self.assertFalse((home / "train").exists())
            self.assertFalse((home / "model.new").exists())

    def test_setup_restores_previous_model_if_swap_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            body = f"""
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  shift 2
  [ "$1" = "--clear" ] && shift
  mkdir -p "$1/bin"
  ln -sf "{root / "fake_python.sh"}" "$1/bin/python"
  exit 0
fi
if [ "$1" = "-B" ]; then
  mkdir -p "$3"
  printf 'new-model' > "$3/sentinel"
  exit 0
fi
exit 0
"""
            script, fake_py = _setup_sandbox(root, body)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            real_mv = shutil.which("mv")
            self.assertIsNotNone(real_mv)
            mv_wrap = bin_dir / "mv"
            _make_fake_python(
                mv_wrap,
                f'if [ "$1" = "data/question-matcher/model.new" ] && '
                f'[ "$2" = "data/question-matcher/model" ]; then exit 1; fi\n'
                f'exec "{real_mv}" "$@"',
            )
            env = {
                **os.environ,
                "PYTHON": str(fake_py),
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
            }
            result = subprocess.run(
                ["bash", str(script)], env=env, capture_output=True, text=True
            )
            home = root / "data/question-matcher"
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((home / "model/sentinel").read_text(), "old-model")
            self.assertEqual((home / "venv/sentinel").read_text(), "old-venv")
            self.assertFalse((home / "model.old").exists())
            self.assertFalse((home / "model.new").exists())
            self.assertFalse((home / "venv.new").exists())

    def test_setup_and_save_stay_inside_data_question_matcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "calls.log"
            body = f"""
printf '%s\\n' "$*" >> "{log}"
if [ "$1" = "-m" ] && [ "$2" = "venv" ]; then
  shift 2
  [ "$1" = "--clear" ] && shift
  mkdir -p "$1/bin"
  ln -sf "{root / "fake_python.sh"}" "$1/bin/python"
  exit 0
fi
if [ "$1" = "-B" ]; then
  mkdir -p "$3"
  printf 'new-model' > "$3/sentinel"
  exit 0
fi
exit 0
"""
            script, fake_py = _setup_sandbox(root, body)
            env = {**os.environ, "PYTHON": str(fake_py)}
            result = subprocess.run(
                ["bash", str(script)], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = log.read_text(encoding="utf-8").splitlines()
            pip_calls = [line for line in calls if line.startswith("-m pip install")]
            self.assertEqual(len(pip_calls), 2)
            for line in pip_calls:
                self.assertIn("--no-cache-dir", line)
            self.assertTrue(
                any(
                    line.startswith("-B tools/question_matcher/train.py")
                    for line in calls
                )
            )
            self.assertTrue(
                any(
                    line.startswith("-I -B tools/question_matcher/predict.py")
                    for line in calls
                )
            )

            train = _load_train()
            output = root / "model.new"
            base = root / "base"
            base.mkdir()
            (base / "tokenizer.json").write_text("{}", encoding="utf-8")
            exported_paths = []

            def fake_export(model, args, target, **kwargs):
                target_path = Path(target)
                exported_paths.append(target_path)
                target_path.write_bytes(b"onnx")

            train.torch.onnx.export = fake_export
            train.save(object(), ["none"], base, output)
            self.assertEqual(len(exported_paths), 1)
            self.assertTrue(exported_paths[0].is_relative_to(output))
            self.assertEqual(
                sorted(item.name for item in output.iterdir()),
                ["kinds.json", "model.onnx", "tokenizer.json"],
            )


if __name__ == "__main__":
    unittest.main()
