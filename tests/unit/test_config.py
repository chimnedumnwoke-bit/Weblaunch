"""Config loader tests (spec §0.4: "Startup MUST fail loudly on invalid config").

Covers: the real config/ directory in the repo loads cleanly, and each class of mistake
(missing file, bad YAML, schema violation, cross-field invariant violation) aborts loudly
via ConfigError rather than silently falling back to a default.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from scout.config import ConfigError, load_config

REPO_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


def test_real_config_directory_loads_cleanly() -> None:
    cfg = load_config(REPO_CONFIG_DIR)
    assert cfg.models.roles["planner"].model
    assert cfg.tiers.tiers["T1"].weight == pytest.approx(0.95)
    assert cfg.predicates.predicates["parent_of"].s == ["ORGANISATION"]
    assert cfg.approvals.approvals["EXPORT"].who_may_approve == ["OWNER"]


def _copy_config(tmp_path: Path) -> Path:
    dest = tmp_path / "config"
    dest.mkdir()
    for src in REPO_CONFIG_DIR.glob("*.yaml"):
        (dest / src.name).write_text(src.read_text(encoding="utf-8"), encoding="utf-8")
    return dest


def test_missing_file_aborts(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    (dest / "tiers.yaml").unlink()
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert any("tiers.yaml" in e and "not found" in e for e in exc_info.value.errors)


def test_unparsable_yaml_aborts(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    (dest / "confidence.yaml").write_text("bands: {HIGH: [unterminated\n", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert any("confidence.yaml" in e for e in exc_info.value.errors)


def test_unknown_key_rejected(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    data = yaml.safe_load((dest / "monitoring.yaml").read_text(encoding="utf-8"))
    data["totally_unexpected_field"] = True
    (dest / "monitoring.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert any("monitoring.yaml" in e for e in exc_info.value.errors)


def test_out_of_range_value_rejected(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    data = yaml.safe_load((dest / "confidence.yaml").read_text(encoding="utf-8"))
    data["bands"]["HIGH"] = 1.5  # confidence bands must be in [0, 1]
    (dest / "confidence.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(dest)


def test_verifier_model_must_differ_from_extractor(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    data = yaml.safe_load((dest / "models.yaml").read_text(encoding="utf-8"))
    data["roles"]["verifier"]["model"] = data["roles"]["extractor"]["model"]
    (dest / "models.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert any("verifier" in e and "extractor" in e for e in exc_info.value.errors)


def test_recursion_thresholds_must_be_ordered(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    data = yaml.safe_load((dest / "recursion.yaml").read_text(encoding="utf-8"))
    data["thresholds"]["auto_run"] = 0.1
    data["thresholds"]["enqueue"] = 0.9
    (dest / "recursion.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    with pytest.raises(ConfigError):
        load_config(dest)


def test_empty_file_aborts(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    (dest / "entity_types.yaml").write_text("", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert any("entity_types.yaml" in e and "empty" in e for e in exc_info.value.errors)


def test_all_errors_reported_together(tmp_path: Path) -> None:
    dest = _copy_config(tmp_path)
    (dest / "tiers.yaml").unlink()
    (dest / "entity_types.yaml").write_text("", encoding="utf-8")
    with pytest.raises(ConfigError) as exc_info:
        load_config(dest)
    assert len(exc_info.value.errors) >= 2
