"""A staff member viewing the Begrepp list in the admin."""

import pytest
from django.urls import reverse

pytestmark = pytest.mark.django_db


def test_concept_list_shows_the_uuid_column(admin_user_authenticated_client, concept, dictionary):
    """The Begrepp list has a UUID column showing each concept's UUID."""
    response = admin_user_authenticated_client.get(
        reverse("admin:term_list_concept_changelist"),
        {"dictionaries__dictionary_id__exact": dictionary.dictionary_id},
    )
    content = response.content.decode()
    assert response.status_code == 200
    assert "column-uuid" in content
    assert str(concept.uuid) in content
