import base64
import difflib
import html
import io
import json
import logging
from typing import Any

import pandas as pd
from django.contrib import admin, messages
from django.contrib.auth.models import Group
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import DatabaseError, transaction
from django.db.models import Count
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils.encoding import force_str
from django.utils.safestring import mark_safe

from term_list.forms import (ColumnMappingForm, ConceptExternalFilesInlineForm,
                             ExcelImportForm)
from term_list.models import (DEFAULT_STATUS, STATUS_CHOICES, Attribute,
                              AttributeValue, Concept, ConceptExternalFiles,
                              Dictionary, Synonym)

logger = logging.getLogger(__name__)

VALUE_FIELD_MAP = {
    "string": "value_string",
    "text": "value_text",
    "integer": "value_integer",
    "decimal": "value_decimal",
    "boolean": "value_boolean",
    "url": "value_url"
}


def add_non_breaking_space_to_status(status_item):

    if status_item:
        length = len(status_item)
        length_to_add = 12 - length
        for x in range(length_to_add):
            if x % 2 == 0:
                status_item += '&nbsp;'
            else:
                status_item = '&nbsp;' + status_item
        return mark_safe(status_item)

def conditional_lowercase(cell):
    words = cell.split(' ')
    new_word = []
    for word in words:
        if word.isupper():
            new_word.append(word.strip())
        else:
            new_word.append(word.strip().lower())
    return ' '.join(new_word)


def normalize_choice_value(raw_value, choices):
    """
    Convert an imported value to the canonical value defined in `choices`.
    """
    if raw_value in [None, ""]:
        return raw_value, True

    normalised = force_str(raw_value).strip()
    if not normalised:
        return "", True

    lookup = {}
    for db_value, display in choices:
        canonical = force_str(db_value)
        lookup[canonical.casefold()] = canonical
        lookup[force_str(display).casefold()] = canonical

    matched = lookup.get(normalised.casefold())
    if matched is not None:
        return matched, True
    return normalised, False

class ConceptExternalFilesInline(admin.TabularInline):
    model = ConceptExternalFiles
    form = ConceptExternalFilesInlineForm
    fk_name = "concept"
    extra = 1
    fields = ("support_file",)
    verbose_name = "Externt kontextfil"
    verbose_name_plural = "Externa kontextfiler"


class DictionaryRestrictedInlineMixin:

    parent_model_admin: Any = None  # Assigned by the parent ModelAdmin
    model: Any = None

    def get_formset(self, request, obj=None, **kwargs):
        self.parent_model_admin = kwargs.pop('parent_model_admin', None)
        return super().get_formset(request, obj, **kwargs)  # type: ignore[misc]

    def _require_parent_admin(self):
        if not self.parent_model_admin:
            raise AttributeError(
                f"{self.__class__.__name__} requires 'parent_model_admin' to be set."
            )

    def get_accessible_dictionaries(self, request):
        """
           Works for both InlineModelAdmin (has parent_model_admin) and ModelAdmin (no parent).
        """
        # If we're an inline and have a parent, delegate to the parent admin.
        parent = getattr(self, "parent_model_admin", None)
        if parent is not None:
            return parent.get_accessible_dictionaries(request)

        # We're on the parent ModelAdmin (no parent_model_admin here).
        if request.user.is_superuser:
            return Dictionary.objects.all()
        return Dictionary.objects.filter(
            groups__in=request.user.groups.all()
        ).distinct()

    def _has_permission(self, request, obj=None) -> Any:
        # Django calls inline perms early (before parent is injected).
        # Be permissive until we have both an object and a parent.
        if obj is None or request.user.is_superuser:
            return True
        if not getattr(self, "parent_model_admin", None):
            # Early call during inline construction — allow, we’ll lock fields later.
            return True
        self._require_parent_admin()
        obj_dicts = self._get_dictionary_from_obj(request, obj)
        accessible = self.get_accessible_dictionaries(request)

        return obj_dicts.filter(pk__in=accessible.values_list('pk', flat=True)).exists()

    def has_view_permission(self, request, obj=None):
        return True

    def has_change_permission(self, request, obj=None):
        return self._has_permission(request, obj)

    def has_add_permission(self, request):
     # Admin itself doesn't need a parent inline to be set.
     if request.user.is_superuser:
         return True
     # Optionally: only allow Add if the user has access to at least one dictionary
     return self.get_accessible_dictionaries(request).exists()



    def get_readonly_fields(self, request, obj=None):
    # Call the internal checker to avoid recursion/early parent requirement
        if obj and not self._has_permission(request, obj):
            return [f.name for f in self.model._meta.fields]
        return super().get_readonly_fields(request, obj)  # type: ignore[misc]

    def _get_dictionary_from_obj(self, request, obj):
        # Delegate to the parent admin’s helper
        return self.parent_model_admin._get_dictionary_from_obj(request, obj)

    def get_max_num(self, request, obj=None, **kwargs):
        # Hide the “Add another …” row when user can’t change this obj
        if obj and not self._has_permission(request, obj):
            return 0
        return super().get_max_num(request, obj, **kwargs)  # type: ignore[misc]

class DictionaryRestrictedAdminMixin:
    """
    Used by ModelAdmin (not inlines). No parent_model_admin here.
    """
    def get_accessible_dictionaries(self, request):
        from .models import Dictionary  # adjust import if needed
        if request.user.is_superuser:
            return Dictionary.objects.all()
        return Dictionary.objects.filter(
            groups__in=request.user.groups.all()
        ).distinct()

    def _user_has_dictionary_access(self, request, obj):
        if obj is None or request.user.is_superuser:
            return True
        dictionaries = self._get_dictionary_from_obj(request, obj)
        if dictionaries is None:
            return False
        accessible = self.get_accessible_dictionaries(request).values_list('pk', flat=True)
        return dictionaries.filter(pk__in=accessible).exists()

    def _get_dictionary_from_obj(self, request, obj):
        # Implement in the concrete ModelAdmin
        raise NotImplementedError

    def _has_permission(self, request, obj=None):
        if obj is None or request.user.is_superuser:
            return True
        obj_dicts = self._get_dictionary_from_obj(request, obj)
        accessible = self.get_accessible_dictionaries(request)
        return obj_dicts.filter(pk__in=accessible.values_list('pk', flat=True)).exists()

    def has_view_permission(self, request, obj=None):   return self._has_permission(request, obj)
    def has_change_permission(self, request, obj=None): return self._has_permission(request, obj)
    def has_delete_permission(self, request, obj=None): return self._has_permission(request, obj)

    def has_add_permission(self, request):
        return request.user.is_superuser or self.get_accessible_dictionaries(request).exists()

class ConceptFileImportMixin:

    admin_site: Any = None

    def __init__(self, *args, **kwargs):
        logger.info("ConceptFileImportMixin initialized")
        super().__init__(*args, **kwargs)

    def get_urls(self):

        logger.info('Prepending ConceptFileImportMixin urls to admin urls')
        custom_urls = [
            path('importera-excel/',
                 self.admin_site.admin_view(self.import_excel_view),
                 name="import_excel_view"),
        ]
        urls = super().get_urls()  # type: ignore[misc]

        return custom_urls + urls

    # This will add the button to the changelist view
    def changelist_view(self, request, extra_context=None):
        extra_context = extra_context or {}
        extra_context['import_excel_url'] = reverse('admin:import_excel_view')  # Dynamically add the URL to the context
        return super().changelist_view(request, extra_context=extra_context)  # type: ignore[misc]

    def get_accessible_dictionaries(self, request):
        if request.user.is_superuser:
            return Dictionary.objects.all()
        return Dictionary.objects.filter(
            groups__in=request.user.groups.all()
        ).distinct()

    def get_draft_mappings(self, excel_columns, dictionary_ids):

        """
        Function to get draft mappings by matching Excel columns to model fields.
        """
        draft_mapping = {}

        groups = Group.objects.filter(dictionaries__dictionary_id__in=dictionary_ids).distinct()


        # Get the static fields from the Concept model
        concept_fields = [f.name for f in Concept._meta.get_fields() if f.name not in ['id', 'uuid', 'concept_fk']]

        # Get the dynamic fields from the Attribute model for the selected dictionary
        attributes = Attribute.objects.filter(groups__in=groups).distinct()

        attribute_names = [attr.display_name for attr in attributes]

        # Combine the model fields with the attribute names
        available_fields = concept_fields + attribute_names
        logger.debug(f"Available fields to import: {available_fields}")

        lower_to_original = {field.lower(): field for field in available_fields}

        for column in excel_columns:
            lower_candidates = list(lower_to_original.keys())
            # Use difflib to find the closest match for each column in the model fields
            match_lower = difflib.get_close_matches(column.lower(), lower_candidates, n=1)
            if match_lower:
                draft_mapping[column] = lower_to_original[match_lower[0]]
            else:
                draft_mapping[column] = None  # No close match found

        logger.debug(f'Draft mapping: {draft_mapping}')
        return draft_mapping

    def find_dictionary_column(self, df):
        """Locate dictionary-like column names in the uploaded file."""
        normalized_headers = {str(col).strip().casefold(): col for col in df.columns}

        # common exact variants
        for candidate in ['dictionary', 'dictionaries', 'ordbok', 'ordböcker']:
            if candidate in normalized_headers:
                return normalized_headers[candidate]

        # fuzzy fallback match like 'dictionary' with typos
        match = difflib.get_close_matches('dictionary', list(normalized_headers.keys()), n=1, cutoff=0.7)
        if match:
            return normalized_headers[match[0]]

        return None

    def _validate_import_rows(self, concept_data_list, concept_fields):
        """Check every value against its model field before anything is saved, and return one message per problem."""
        dictionary_names = set(Dictionary.objects.values_list("dictionary_long_name", flat=True))
        dictionary_names.add(force_str(Dictionary._meta.verbose_name_plural))
        skip_keys = {'is_changed', 'is_new', 'synonyms'}
        attributes = {}
        errors = []

        for index, data in enumerate(concept_data_list):
            row = index + 2  # Excel row; row 1 is the header
            prefix = f'Rad {row}, term "{data.get("term")}"'

            concept_data = {k.lower(): v for k, v in data.items() if k.lower() in concept_fields}
            exclude = [f.name for f in Concept._meta.fields
                       if f.name not in concept_data or (concept_data[f.name] is None and f.null)]
            try:
                Concept(**concept_data).clean_fields(exclude=exclude)
            except ValidationError as e:
                for field, field_errors in e.message_dict.items():
                    errors.append(f"{prefix}, fält {field}: {' '.join(field_errors)}")

            for attr_name, attr_value in data.items():
                if (attr_name.lower() in concept_fields or attr_name in dictionary_names
                        or attr_name in skip_keys or attr_value in [None, "", [], {}, set()]):
                    continue
                if attr_name not in attributes:
                    # Attributes without a group are skipped (with a warning) when saving
                    attributes[attr_name] = (Attribute.objects.filter(display_name__iexact=attr_name,
                                                                      groups__isnull=False).first())
                attribute_obj = attributes[attr_name]
                if attribute_obj is None:
                    continue

                value_field = VALUE_FIELD_MAP.get(attribute_obj.data_type, "value_string")
                exclude = [f.name for f in AttributeValue._meta.fields if f.name != value_field]
                try:
                    AttributeValue(**{value_field: attr_value}).clean_fields(exclude=exclude)
                except ValidationError as e:
                    for field_errors in e.message_dict.values():
                        errors.append(f"{prefix}, fält {attr_name}: {' '.join(field_errors)}")

        return errors

    def import_excel_view(self, request):

        CONCEPT_FIELDS = {field.name.lower() for field in Concept._meta.get_fields() if not field.is_relation}
        chosen_dictionary: Dictionary | None = None

        if 'apply' in request.POST:
            logger.debug("Apply button pressed, handling uploaded import file")
            # Process the uploaded file and prepare it for column mapping
            form = ExcelImportForm(request.POST, request.FILES)
            if form.is_valid():

                excel_file = request.FILES['excel_file']
                file_data = excel_file.read()
                encoded_excel_file = base64.b64encode(file_data).decode('utf-8')

                # Read the Excel file
                df = pd.read_excel(io.BytesIO(file_data), engine='openpyxl')

                # clean up the import data
                empty_cols = [col for col in df.columns if df[col].isnull().all()]
                logger.warning(f"Empty columns in import file: {empty_cols}..dropping from import")
                df.drop(empty_cols, axis=1, inplace=True)

                columns = df.columns.tolist()

                # Check if the dictionary column is present in the Excel file
                available_dictionaries = self.get_accessible_dictionaries(request)
                dictionary_in_excel = False
                chosen_dictionary = None
                dict_col = self.find_dictionary_column(df)
                if dict_col is not None:
                    unique_dicts = df[dict_col].dropna().unique()
                    if len(unique_dicts) == 1:
                        chosen_dictionary = force_str(unique_dicts[0]).strip()
                        # Older exports wrote dictionary_name, so accept either name here
                        dictionary_obj = (
                            Dictionary.objects.filter(dictionary_long_name=chosen_dictionary).first()
                            or Dictionary.objects.filter(dictionary_name=chosen_dictionary).first()
                        )
                        if dictionary_obj is None:
                            messages.error(request, f"Ordbok '{chosen_dictionary}' från filen finns inte i DB, vänligen dubbelkolla stavningen.")
                            return redirect("admin:import_excel_view")
                        # Later steps look the dictionary up by its long name
                        chosen_dictionary = dictionary_obj.dictionary_long_name
                        dictionary_in_excel = True
                    else:
                        # If multiple dictionaries are present, let user select manually
                        messages.warning(request, "Flera ordböcker hittades i Excel-filen. Vänligen välj en från listan istället.")

                # Get draft mappings
                draft_mapping = self.get_draft_mappings(columns, available_dictionaries)
                # Show the mapping form
                #initial_mapping = {col: draft_mapping[col] for col in columns}

                initial_data = {
                    'excel_file': encoded_excel_file
                }

                # Merge with the initial_mapping
                initial_data.update(draft_mapping)

                mapping_form = ColumnMappingForm(
                    columns=columns,
                    model_fields=draft_mapping.values(),
                    available_dictionaries=[(dict.dictionary_id,
                                             dict.dictionary_name) for dict in available_dictionaries],
                    initial=initial_data,
              )


            return render(request, 'admin/column_mapping.html', {
                'mapping_form': mapping_form,
                'dictionary_in_excel': dictionary_in_excel,
                'chosen_dictionary': chosen_dictionary if dictionary_in_excel else None
                })
        # Step 2: Handle intermediate confirmation page
        if 'apply_mapping' in request.POST:
            try:
                # Assume form contains the parsed data from the uploaded file
                logger.debug("Mapping accepted, creating new terms and attributes in DB")
                json_column_mapping = json.loads(request.POST.get('column_mapping_json'))

                if request.POST.get('dictionary-in-file'):
                    chosen_dictionary = Dictionary.objects.get(
                        dictionary_long_name=request.POST.get('dictionary-in-file')
                    )
                elif request.POST.get('dictionary'):
                    chosen_dictionary = Dictionary.objects.get(
                        dictionary_id=request.POST.get('dictionary')
                    )
                else:
                    messages.error(request, "Du måste välja en ordbok för importen")
                    return redirect("admin:import_excel_view")

                # the mapping of this is not quite right...I want the sqwedish headers in the
                # json_column_mapping['synonyms'] = Synonym._meta.verbose_name_plural
                logger.debug(f'adding key - {json_column_mapping=}')
                column_mapping = {k: force_str(v) for k, v in json_column_mapping.items() if v not in [None, '', [], {}, set()]}

                df = pd.read_excel(io.BytesIO(base64.b64decode(request.POST.get('excel_file'))), engine='openpyxl')

                available_dictionaries = self.get_accessible_dictionaries(request)
                dictionary_names = set(Dictionary.objects.values_list("dictionary_long_name", flat=True))
                dictionary_names.add(force_str(Dictionary._meta.verbose_name_plural))

                concept_data_list = []
                invalid_status_values = set()

                for _, row in df.iterrows():
                    data = {force_str(column_mapping[col]): row[col] for col in df.columns if column_mapping.get(col)}
                    data = {k: None if pd.isna(v) else v for k, v in data.items()}
                    data['term'] = conditional_lowercase(data.get('term'))
                    # if data.get('term') == "korv": set_trace()

                    if data.get('definition') is not None:
                        data['definition'] = str(data.get('definition')).replace('\u200b','').strip() if data.get('definition') is not None else ''
                    status_value = data.get('status')
                    if status_value is not None:
                        normalised_status, is_valid_status = normalize_choice_value(status_value, STATUS_CHOICES)
                        if is_valid_status:
                            data['status'] = normalised_status
                        else:
                            invalid_status_values.add(force_str(status_value).strip())
                            data['status'] = DEFAULT_STATUS

                    assert chosen_dictionary is not None, "Dictionary must be set before processing concepts"
                    data[force_str(Dictionary._meta.verbose_name_plural)] = chosen_dictionary.dictionary_long_name
                    try:
                        existing_begrepp = Concept.objects.get(term=data.get('term'), dictionaries=chosen_dictionary)

                        is_changed = False
                        for field, value in data.items():
                            # Get the corresponding field value from the existing object
                            existing_value = getattr(existing_begrepp, field, None)
                            if str(existing_value) != str(value):  # Convert both to string for safe comparison
                                is_changed = True
                                continue

                        data['is_changed'] = is_changed
                        data['is_new'] = True
                        concept_data_list.append(data)

                    except Concept.DoesNotExist:
                        # Create a new Concept if it doesn't exist
                        data['is_changed'] = False
                        data['is_new'] = True
                        concept_data_list.append(data)
                if invalid_status_values:
                    messages.warning(
                        request,
                        "Ogiltiga statusvärden hittades i importfilen och ersattes med standardstatus: "
                        f"{', '.join(sorted(invalid_status_values))}."
                    )

                column_headers = [
                    {
                        "key": header,
                        "label": "Ordbok" if header in dictionary_names else header,
                    }
                    for header in column_mapping.values()
                ]
                #Render the confirmation page
                return render(request, 'admin/confirm_mapping.html', {
                    'concept_data_list': concept_data_list,
                    'concept_data_list_json': json.dumps(concept_data_list, ensure_ascii=False),
                    'column_headers': column_headers,
                })
            except ValueError as e:
                logger.exception("ValueError during apply_mapping")
                messages.error(request, f"Ett fel uppstod vid bearbetning av mappningen: {str(e)}")
                return redirect("admin:import_excel_view")
            except Exception:
                logger.exception("Unexpected error during apply_mapping")
                messages.error(request, "Ett oväntat fel uppstod vid bearbetning av importen. Kontakta administratören.")
                return redirect("admin:import_excel_view")

        # Step 3: Final creation or update after confirmation
        if 'confirm_import' in request.POST:

            unescaped_data = html.unescape(request.POST.get('concept_data_list'))

            try:
                concept_data_list = json.loads(unescaped_data)
            except json.JSONDecodeError as e:
                messages.error(request, f"Error decoding JSON: {e}")
                return redirect("admin:term_list_concept_changelist")

            errors = self._validate_import_rows(concept_data_list, CONCEPT_FIELDS)
            if errors:
                for error in errors:
                    messages.error(request, error)
                messages.error(request, "Inget från filen har sparats. Rätta felen och importera igen.")
                return redirect("admin:import_excel_view")

            skipped_attributes = set()
            try:
                with transaction.atomic():
                    for index, data in enumerate(concept_data_list):
                        # Used to say where the import stopped if the database rejects a value
                        current_row, current_term, current_field = index + 2, data.get('term'), 'term'

                        # Remove 'dictionaries' from the data dictionary since we can't pass M2M fields to update_or_create,
                        # additionally is_update is not part of the Concept model.

                        dictionary_id = data.pop(Dictionary._meta.verbose_name_plural, [])
                        data.pop('is_changed', None)
                        data.pop('is_new', None)

                        # Separate Concept Fields dynamically
                        concept_data = {k.lower(): v for k, v in data.items() if k.lower() in CONCEPT_FIELDS}

                        synonym_data = data.get('synonyms', [])
                        if data.get('synonyms'):
                            data.pop('synonyms')

                        # Separate Attribute Fields (EAV fields)
                        dictionary_names = set(
                            Dictionary.objects.values_list("dictionary_long_name", flat=True)
                        )
                        attribute_data = {k: v for k, v in data.items() if k.lower() not in CONCEPT_FIELDS and k not in dictionary_names}

                        # Prefer term + dictionary constraint, so we don't pull the same term from another dictionary
                        term_value = data.get('term')
                        concept_query = Concept.objects.filter(term=term_value)
                        dictionary_obj = None
                        if dictionary_id:
                            dictionary_obj = Dictionary.objects.filter(dictionary_long_name=dictionary_id).first()
                            if dictionary_obj is not None:
                                concept_query = concept_query.filter(dictionaries=dictionary_obj)

                        if concept_query.exists():
                            concept_instance = concept_query.first()
                            assert concept_instance is not None, "Concept query returned None despite exists() check"
                            for field, value in concept_data.items():
                                # A blank cell (value is None) means the column wasn't really
                                # provided for this row, so the existing value is kept.
                                if value is None:
                                    continue
                                if str(getattr(concept_instance, field, None)) != str(value):
                                    setattr(concept_instance, field, value)
                            concept_instance.save()
                        else:
                            concept_instance = Concept.objects.create(**concept_data)

                        current_field = 'synonyms'
                        if synonym_data:
                            split_synonyms = [synonym for synonym in synonym_data.split(',') if synonym not in ['', None]]
                            synonyms = [Synonym(synonym=synonym, concept=concept_instance) for synonym in split_synonyms]
                            Synonym.objects.bulk_create(synonyms)

                        # Handle the M2M relation (dictionaries)
                        current_field = force_str(Dictionary._meta.verbose_name_plural)
                        if dictionary_obj and not concept_instance.dictionaries.filter(pk=dictionary_obj.pk).exists():
                            concept_instance.dictionaries.add(dictionary_obj)

                        for attr_name, attr_value in attribute_data.items():
                            current_field = attr_name
                            # Try to locate attribute; create if missing
                            attribute_obj = Attribute.objects.filter(display_name__iexact=attr_name).first()
                            if attribute_obj is None:
                                attribute_obj, _ = Attribute.objects.get_or_create(display_name=attr_name)
                            # Get the correct field to update
                            if attr_value in [None, "", [], {}, set()]:
                                continue

                            value_field = VALUE_FIELD_MAP.get(attribute_obj.data_type, "value_string")
                            # Prepare the data dynamically
                            defaults = {value_field: attr_value}

                            if not attribute_obj.groups.exists():
                                logger.warning(
                                    "Skipping attribute '%s' because it is missing group assignments",
                                    attr_name,
                                )
                                skipped_attributes.add(attr_name)
                                continue
                            AttributeValue.objects.update_or_create(
                                term=concept_instance,
                                attribute=attribute_obj,
                                defaults=defaults,
                            )

                        # for attr_name, attr_value in attribute_data.items():
                        #     attribute_obj, _ = Attribute.objects.get_or_create(display_name__iexact=attr_name)
                        #     # Get the correct field to update

                        #     attribute_value, _ = AttributeValue.objects.update_or_create(
                        #     term=concept_instance,
                        #     attribute=attribute_obj,
                        #     defaults=defaults
                        # )
            except DatabaseError as e:
                logger.exception("Database error during confirm_import")
                messages.error(
                    request,
                    f'Rad {current_row}, term "{current_term}", fält {current_field}: '
                    f'databasen avvisade värdet ({e}). Inget från filen har sparats.'
                )
                return redirect("admin:import_excel_view")

            if skipped_attributes:
                messages.warning(
                    request,
                    "Följande attribut tillhör ingen grupp och importerades inte: "
                    f"{', '.join(sorted(skipped_attributes))}."
                )
            messages.success(request, "Data från filen importerad!")
            return redirect("admin:term_list_concept_changelist")

        # If no valid form submission, render the upload page again
        form = ExcelImportForm()
        return render(request, 'admin/excel_upload.html', {
            'form': form
        })


def fetch_attributes(request):

    dictionary_id = request.GET.get('dictionary_id')
    if not dictionary_id:
        return JsonResponse({'error': 'No dictionary ID provided'}, status=400)
    try:
        if not Dictionary.objects.get(pk=dictionary_id):
            pass
    except ObjectDoesNotExist:
        return JsonResponse({'error': 'Dictionary with that ID not found'}, status=404)


    # Fetch attributes linked to the dictionary's groups
    attributes = Attribute.objects.filter(groups__dictionaries__dictionary_id=dictionary_id).distinct()

    # Serialize attributes
    attribute_data = [
        {'id': getattr(attr, 'id', None), 'display_name': getattr(attr, 'display_name', ''), 'data_type': getattr(attr, 'data_type', '')}
        for attr in attributes
    ]
    return JsonResponse({'attributes': attribute_data})

class DuplicateTermFilter(admin.SimpleListFilter):
    title = 'Term dubbletter'
    parameter_name = 'duplicates'

    def lookups(self, request, model_admin):
        # Define the filter options: 'Show duplicates' or 'Show all'
        return (
            ('duplicates', 'Visa dupliceringar'),
        )

    def queryset(self, request, queryset):
        # If 'duplicates' is selected, filter for terms that have duplicates
        if self.value() == 'duplicates':
            # Get terms that have more than one entry (i.e., duplicates)
            duplicate_terms = queryset.values('term').annotate(term_count=Count('term')).filter(term_count__gt=1)
            # Filter queryset to include only those terms
            return queryset.filter(term__in=[item['term'] for item in duplicate_terms]).order_by('term')
        return queryset


class DictionaryFilter(admin.SimpleListFilter):
    title = 'ordbok'
    parameter_name = 'dictionary'

    def lookups(self, request, model_admin):
        # Works for both Concept and Synonym, via concept__dictionaries or dictionaries
        return [
            (d.dictionary_name, d.dictionary_long_name)
            for d in Dictionary.objects.annotate(count=Count('concept')).filter(count__gt=0)
        ] + [('no_dictionary', 'Inga Ordböcker')]

    def queryset(self, request, queryset):
        model = queryset.model.__name__.lower()

        if self.value() == 'no_dictionary':
            if model == 'concept':
                return queryset.filter(dictionaries__isnull=True)
            elif model == 'synonym':
                return queryset.filter(concept__dictionaries__isnull=True)
        elif self.value():
            if model == 'concept':
                return queryset.filter(dictionaries__dictionary_name=self.value())
            elif model == 'synonym':
                return queryset.filter(concept__dictionaries__dictionary_name=self.value())

        return queryset
