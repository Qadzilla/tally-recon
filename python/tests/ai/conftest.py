"""Shared Q&A fixture: the evaluation's demo workspace, built once per test session."""

from __future__ import annotations

import pytest

from tally.ai.qa_eval import eval_data
from tally.ai.tools import QAData


@pytest.fixture(scope="session")
def qa_data(tmp_path_factory: pytest.TempPathFactory) -> QAData:
    return eval_data(tmp_path_factory.mktemp("qa") / "demo")
