import uuid

from django.db import migrations


def populate_uuids(apps, schema_editor):
    Concept = apps.get_model('term_list', 'Concept')
    HistoricalConcept = apps.get_model('term_list', 'HistoricalConcept')

    uuid_by_id = {}
    for concept in Concept.objects.filter(uuid__isnull=True):
        concept.uuid = uuid.uuid4()
        concept.save(update_fields=['uuid'])
    uuid_by_id.update(Concept.objects.values_list('id', 'uuid'))

    history_ids = HistoricalConcept.objects.filter(uuid__isnull=True).values_list('id', flat=True).distinct()
    for concept_id in history_ids:
        value = uuid_by_id.get(concept_id) or uuid.uuid4()
        HistoricalConcept.objects.filter(id=concept_id, uuid__isnull=True).update(uuid=value)


class Migration(migrations.Migration):

    dependencies = [
        ('term_list', '0013_concept_uuid'),
    ]

    operations = [
        migrations.RunPython(populate_uuids, migrations.RunPython.noop),
    ]
