"""late_members on a gold fact: default, all, off, and refused values."""

import pytest
from pydantic import ValidationError

from olc.models._nested import Materialization


def test_unset_and_forms_parse():
    assert Materialization().late_members is None
    assert Materialization(late_members={"auto_days": 7}).late_members.auto_days == 7
    assert (
        Materialization(late_members={"auto_days": "all"}).late_members.auto_days
        == "all"
    )
    assert Materialization(late_members={}).late_members.auto_days == 30
    assert Materialization(late_members=False).late_members is False


@pytest.mark.parametrize(
    "bad", [{"auto_days": 0}, {"auto_days": True}, {"auto_days": "soon"}, {"days": 7}]
)
def test_bad_values_are_refused(bad):
    with pytest.raises(ValidationError):
        Materialization(late_members=bad)
