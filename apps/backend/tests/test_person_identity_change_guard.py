from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError

from database.schemas.person_schema import PersonUpdate
from routers import person as routes


@pytest.fixture
def existing_profile(monkeypatch):
    profile = SimpleNamespace(id=uuid4(), user_id=uuid4(),
                              national_id="SYN-ORIGINAL", passport_number=None,
                              first_name="Synthetic")
    db = Mock()
    monkeypatch.setattr(routes, "person_or_404", lambda *_: profile)
    monkeypatch.setattr(routes, "assert_can_manage_person", Mock())
    monkeypatch.setattr(routes, "ensure_unique_identity", Mock())
    return profile, db


@pytest.mark.parametrize("requested", ["SYN-OTHER", None, ""])
def test_direct_person_update_rejects_changed_or_removed_national_id(existing_profile, requested):
    profile, db = existing_profile
    with pytest.raises(HTTPException) as error:
        routes.update_person(profile.id, PersonUpdate(national_id=requested, first_name="Changed"),
                             None, None, db, SimpleNamespace(id=profile.user_id))
    assert error.value.status_code == 409
    assert profile.national_id == "SYN-ORIGINAL"
    assert profile.first_name == "Synthetic"
    db.commit.assert_not_called()


def test_same_national_id_allows_other_profile_changes(existing_profile):
    profile, db = existing_profile
    result = routes.update_person(profile.id, PersonUpdate(national_id=" SYN-ORIGINAL ", first_name="Updated"),
                                  None, None, db, SimpleNamespace(id=profile.user_id))
    assert result.national_id == "SYN-ORIGINAL"
    assert result.first_name == "Updated"
    db.commit.assert_called_once()


def test_integrity_conflict_rolls_back_without_reflecting_identity(existing_profile):
    profile, db = existing_profile
    db.commit.side_effect = IntegrityError("synthetic", {}, Exception("synthetic private data"))
    with pytest.raises(HTTPException) as error:
        routes.update_person(profile.id, PersonUpdate(passport_number="SYN-PASSPORT"),
                             None, None, db, SimpleNamespace(id=profile.user_id))
    assert error.value.status_code == 409
    assert "synthetic private data" not in str(error.value.detail)
    db.rollback.assert_called_once()
