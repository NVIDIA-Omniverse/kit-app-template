# SPDX-FileCopyrightText: Copyright (c) 2026 NVIDIA CORPORATION & AFFILIATES. All rights reserved.
# SPDX-License-Identifier: LicenseRef-NvidiaProprietary
import pytest
from version_locks_common import check_locked_support


@pytest.fixture
def lock(tmp_path):
    path = tmp_path / "version_locks.kit"
    path.write_text(
        '[dependencies]\n"omni.public" = { version = "=2.0.0" }\n'
        '[settings.app.exts]\nenabled = ["omni.public-2.0.0", "omni.transitive-1.2.3"]\n'
    )
    return path


def test_internal_transitive_pin_requires_an_exact_exception(lock):
    levels = {"omni.public-2.0.0": "", "omni.transitive-1.2.3": "internal"}
    exceptions = lock.with_name("internal-exceptions.toml")
    with pytest.raises(ValueError, match="omni.transitive-1.2.3: support_level is internal"):
        check_locked_support(lock, levels)
    exceptions.write_text('allowed = ["omni.transitive-1.2.2"]')
    with pytest.raises(ValueError, match="omni.transitive-1.2.3: support_level is internal"):
        check_locked_support(lock, levels)
    exceptions.write_text('allowed = ["omni.transitive-1.2.3"]')
    check_locked_support(lock, levels)


def test_missing_registry_metadata_or_wrong_resolved_version_fails(lock):
    levels = {"omni.public-2.0.0": None, "omni.transitive-1.3.0": ""}
    with pytest.raises(ValueError) as exc:
        check_locked_support(lock, levels)
    assert "omni.public-2.0.0: package metadata unavailable" in str(exc.value)
    assert "omni.transitive-1.2.3: package metadata unavailable" in str(exc.value)
