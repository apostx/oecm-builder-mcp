"""Adapter to a locally installed, trusted OECM reference CLI, from a checkout of oecm-tools."""

import json
import os
import subprocess
import tempfile
from pathlib import Path
from .store import check_model

# Where a checkout keeps the schemas: that of oecm-tools, and one from before the reference tooling
# left the repository of the specification.
SCHEMAS = ("packages/specification/schemas", "schemas")


def diagnostics(result):
    """The diagnostics of the reference CLI's JSON report: code, severity, message and the JSON
    Pointer of the value, as the CLI gives them; none when it wrote no report."""
    try:
        report = json.loads(result.get("stdout") or "")
    except ValueError:
        return []
    found = []
    for each in report.get("results", []) if isinstance(report, dict) else []:
        for diagnostic in each.get("diagnostics", []) if isinstance(each, dict) else []:
            if isinstance(diagnostic, dict):
                found.append(
                    {
                        key: diagnostic[key]
                        for key in ("code", "severity", "message", "path")
                        if key in diagnostic
                    }
                )
    return found


class Validator:
    def __init__(self, checkout=None):
        self.checkout = Path(checkout).expanduser().resolve() if checkout else None

    def run(self, command, model):
        check_model(model)
        if not self.checkout:
            raise ValueError(
                "Set OECM_CHECKOUT to a trusted local checkout of oecm-tools with npm dependencies installed"
            )
        cli = self.checkout / "packages/cli/src/main.ts"
        if not cli.is_file():
            raise ValueError(
                "OECM CLI not found in the configured checkout; OECM_CHECKOUT must be a checkout of "
                "https://github.com/oecm-org/oecm-tools, not of the OECM specification"
            )
        with tempfile.TemporaryDirectory(prefix="oecm-builder-") as tmp:
            path = Path(tmp) / "model.json"
            path.write_text(json.dumps(model, ensure_ascii=False), encoding="utf-8")
            args = ["node", str(cli), command, str(path), "--offline"]
            if command in ("validate", "reliability"):
                args += ["--format", "json"]
            proc = subprocess.run(
                args, cwd=tmp, capture_output=True, text=True, timeout=120, check=False
            )
            result = {
                "valid": proc.returncode == 0,
                "exitCode": proc.returncode,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
            }
            if command == "migrate" and proc.returncode == 0:
                result["model"] = json.loads(path.read_text(encoding="utf-8"))
                check_model(result["model"])
            return result

    def validate(self, model):
        return self.run("validate", model)

    def reliability(self, model):
        result = self.run("reliability", model)
        if not result["valid"]:
            raise ValueError(
                "Reliability assessment failed: "
                + result["stdout"]
                + " "
                + result["stderr"]
            )
        return json.loads(result["stdout"])

    def migrate(self, model):
        result = self.run("migrate", model)
        if not result["valid"]:
            raise ValueError(
                "OECM migration failed: " + result["stderr"] + " " + result["stdout"]
            )
        migrated = result["model"]
        check = self.validate(migrated)
        if not check["valid"]:
            raise ValueError("Migrated model failed validation")
        return migrated

    def schema(self, version, path):
        if not self.checkout:
            raise ValueError("OECM_CHECKOUT is not configured")
        if (
            not version
            or not all(p.isdigit() for p in version.split("."))
            or len(version.split(".")) != 2
        ):
            raise ValueError("Invalid version")
        directory = next(
            (self.checkout / each for each in SCHEMAS if (self.checkout / each).is_dir()),
            None,
        )
        if directory is None:
            raise ValueError("OECM schemas not found in configured checkout")
        root = (directory / version).resolve()
        if not root.is_relative_to(self.checkout):
            raise ValueError("Invalid schema root")
        if path is None:
            return {
                "files": sorted(
                    str(p.relative_to(root))
                    for p in root.rglob("*.json")
                    if p.resolve().is_relative_to(root)
                )
            }
        p = (root / path).resolve()
        if not p.is_relative_to(root) or p.suffix != ".json" or not p.is_file():
            raise ValueError("Unknown schema file")
        return json.loads(p.read_text(encoding="utf-8"))
