"""Tests for dependency-free .env loading."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from job_radar import environment


class EnvironmentTests(unittest.TestCase):
    def test_loads_values_without_overriding_process_environment(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "FROM_FILE='loaded'\nEXISTING=file-value\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"EXISTING": "process-value"}, clear=True):
                environment.load_env_file(env_file)
                self.assertEqual(os.environ["FROM_FILE"], "loaded")
                self.assertEqual(os.environ["EXISTING"], "process-value")
