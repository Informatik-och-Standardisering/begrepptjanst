"""Model-level data-integrity rules that aren't cleanly reachable through a
single specific view (unlike most behavior in this suite, which is tested
through the workflow that depends on it).
"""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from term_list.tests.factories import (
    AttributeFactory,
    AttributeValueFactory,
    ConceptFactory,
)

pytestmark = pytest.mark.django_db


class TestConceptUuid:
    def test_new_concepts_get_distinct_uuids(self):
        """Saving a concept gives it a UUID without setting one, and each concept gets its own."""
        first = ConceptFactory()
        second = ConceptFactory()
        assert first.uuid is not None
        assert first.uuid != second.uuid

    def test_duplicate_uuid_is_rejected(self):
        """The database refuses a second concept with an existing UUID."""
        existing = ConceptFactory()
        with pytest.raises(IntegrityError), transaction.atomic():
            ConceptFactory(uuid=existing.uuid)


class TestAttributeValueSingleFieldRule:
    def test_clean_allows_exactly_one_populated_value_field(self):
        """clean() does not raise when exactly one value_* field is set."""
        attribute = AttributeFactory(data_type="string")
        value = AttributeValueFactory(attribute=attribute, value_string="hej")
        value.clean()

    def test_clean_rejects_more_than_one_populated_value_field(self):
        """clean() raises ValidationError when more than one value_* field is set on the same row."""
        attribute = AttributeFactory(data_type="string")
        value = AttributeValueFactory(
            attribute=attribute, value_string="hej", value_integer=1
        )
        with pytest.raises(ValidationError):
            value.clean()
