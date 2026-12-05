"""De-identification. This is the module that makes indefinite prompt retention defensible, so
its tests are written as claims about what may and may not survive into the ledger."""

from __future__ import annotations

import pytest

from pfs_telemetry.deidentify import (
    DeidentConfig,
    Identifiers,
    assert_deidentified,
    deidentify_prompt,
    generalise_person_count,
    prompt_fingerprint,
    residual_identifiers,
    undeclared_name_candidates,
)

REFERENCE_PROMPT = (
    "The man in grey basketball t-shirt raises the glass while the woman in a navy blouse "
    "turns toward the table. A white visitor coat sweeps across the lens from the frame edge, "
    "filling it completely."
)

IDENTIFIERS = Identifiers(
    descriptors=("man in grey basketball t-shirt", "woman in a navy blouse"),
    names=("Yossi", "Dana"),
)


def test_salt_must_be_long_enough() -> None:
    """An unsalted or weakly salted hash of a tenant uuid is reversible by anyone who can
    enumerate tenant uuids — which is everyone with read access to operational Postgres."""
    with pytest.raises(ValueError, match="at least 16 characters"):
        DeidentConfig(salt="short")


def test_hash_id_is_stable_and_not_reversible_by_inspection() -> None:
    config = DeidentConfig(salt="salt-that-is-long-enough")
    first = config.hash_id("tenant-dairyco")
    assert first == config.hash_id("tenant-dairyco")
    assert "dairyco" not in first
    assert len(first) == 32


def test_a_different_salt_yields_a_different_pseudonym() -> None:
    a = DeidentConfig(salt="salt-that-is-long-enough")
    b = DeidentConfig(salt="another-salt-long-enough")
    assert a.hash_id("tenant-1") != b.hash_id("tenant-1")


def test_hash_length_is_configurable() -> None:
    config = DeidentConfig(salt="salt-that-is-long-enough", hash_length=16)
    assert len(config.hash_id("tenant-1")) == 16


def test_all_terms_orders_longest_first() -> None:
    """Otherwise 'man' would be replaced inside 'man in grey basketball t-shirt' and leave the
    rest of the descriptor stranded and unmatchable."""
    terms = Identifiers(descriptors=("man", "man in grey basketball t-shirt")).all_terms()
    assert terms[0] == "man in grey basketball t-shirt"


def test_all_terms_deduplicates_and_ignores_blanks() -> None:
    terms = Identifiers(descriptors=("man", " man ", ""), names=("man",)).all_terms()
    assert terms == ("man",)


def test_declared_descriptors_become_positional_placeholders() -> None:
    result = deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS)
    assert "grey basketball t-shirt" not in result.text
    assert "navy blouse" not in result.text
    assert "<person_1>" in result.text
    assert "<person_2>" in result.text
    assert result.person_slots == 2
    assert result.is_clean


def test_placeholders_preserve_who_does_what() -> None:
    """Deleting the descriptor would destroy the referential structure the ledger exists to
    correlate against freeze and dissolve outcomes."""
    result = deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS)
    assert "<person_1> raises the glass" in result.text
    assert "<person_2> turns toward the table" in result.text


def test_the_same_descriptor_twice_reuses_one_slot() -> None:
    prompt = "The man in a red shirt waves. The man in a red shirt then turns."
    result = deidentify_prompt(prompt, Identifiers(descriptors=("man in a red shirt",)))
    assert result.person_slots == 1
    assert result.text.count("<person_1>") == 2


def test_numbering_is_local_to_the_row_and_links_nobody() -> None:
    """`<person_1>` in two rows must mean nothing in common, or the placeholders would become a
    cross-project identifier — the exact thing hashing the tenant was meant to avoid."""
    a = deidentify_prompt("The woman in a navy blouse waves.", IDENTIFIERS)
    b = deidentify_prompt("The man in grey basketball t-shirt waves.", IDENTIFIERS)
    assert "<person_1>" in a.text
    assert "<person_1>" in b.text


def test_undeclared_described_people_are_caught_by_pattern() -> None:
    """The allow-list is the primary mechanism, but a compiler can invent a phrasing the
    analysis stage never reported."""
    result = deidentify_prompt("A boy in a striped hoodie runs past.", Identifiers())
    assert "striped hoodie" not in result.text
    assert result.is_clean


def test_names_are_removed() -> None:
    result = deidentify_prompt("Yossi hands the tray to Dana.", IDENTIFIERS)
    assert "Yossi" not in result.text
    assert "Dana" not in result.text


def test_the_occluder_clause_survives() -> None:
    """A garment as an `Occluder.source_object` identifies nobody, and it is the most valuable
    prompt knowledge in the system — the reference project's best-performing occluder was a
    'white visitor coat'. Scrubbing it would trade real knowledge for zero privacy gain."""
    result = deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS)
    assert "white visitor coat sweeps across the lens" in result.text
    assert result.is_clean


def test_contact_details_and_paths_are_stripped() -> None:
    prompt = (
        "Contact ofir@example.com or +972 50 123 4567, see https://example.com/x, "
        "anchor at tenant-1/project-2/anchors/asset-9.png"
    )
    result = deidentify_prompt(prompt, Identifiers())
    assert "<email>" in result.text
    assert "<phone>" in result.text
    assert "<url>" in result.text
    assert "<path>" in result.text
    assert result.is_clean


def test_extra_terms_cover_project_specific_identifiers() -> None:
    result = deidentify_prompt(
        "The banner reads Dairyco Ramat HaSharon.",
        Identifiers(extra_terms=("Dairyco Ramat HaSharon",)),
    )
    assert "Dairyco" not in result.text


def test_residual_identifiers_flags_a_person_attached_garment() -> None:
    found = residual_identifiers("The woman adjusts her navy blouse.")
    assert any(f.startswith("person_attached_garment") for f in found)


def test_residual_identifiers_ignores_a_garment_used_as_an_object() -> None:
    assert residual_identifiers("A white visitor coat swings in from the frame edge.") == ()


def test_residual_identifiers_flags_a_surviving_declared_term() -> None:
    found = residual_identifiers("Yossi raises the glass.", IDENTIFIERS)
    assert "declared_term:Yossi" in found


def test_residual_findings_are_deduplicated() -> None:
    found = residual_identifiers("Yossi and Yossi.", IDENTIFIERS)
    assert found.count("declared_term:Yossi") == 1


def test_assert_deidentified_passes_clean_text() -> None:
    assert_deidentified(deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS).text, IDENTIFIERS)


def test_assert_deidentified_refuses_identifiable_text() -> None:
    with pytest.raises(ValueError, match="retained indefinitely"):
        assert_deidentified("Yossi in his grey t-shirt raises the glass.", IDENTIFIERS)


def test_generalise_person_count_counts_without_describing() -> None:
    assert generalise_person_count(["a", "b", "c"]) == 3
    assert generalise_person_count([]) == 0


def test_prompt_fingerprint_is_stable_and_content_addressed() -> None:
    """Drift detection is 'same prompt hash, same model, worse metrics over time', so the hash
    must be over the text actually stored."""
    text = deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS).text
    assert prompt_fingerprint(text) == prompt_fingerprint(text)
    assert prompt_fingerprint(text) != prompt_fingerprint(text + " No dissolve.")
    assert len(prompt_fingerprint(text)) == 32


def test_replacement_count_reports_what_was_done() -> None:
    result = deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS)
    assert result.replacements >= 2


# -- undeclared-name heuristic: the belt-and-braces layer --------------------- #
#
# The allow-list is only as complete as the caller. These tests pin the behaviour that makes an
# incomplete caller fail loudly instead of leaking a real name into a store kept forever.


def test_an_undeclared_name_is_flagged_not_silently_kept() -> None:
    result = deidentify_prompt("Dana Peretz raises a cup.", Identifiers())
    assert not result.is_clean
    assert result.residual == ("undeclared_name_candidate:Dana Peretz",)


def test_an_undeclared_name_refuses_the_write() -> None:
    """The loud failure. A caller who forgets `Identifiers` gets an exception, not a leak."""
    with pytest.raises(ValueError, match="undeclared_name_candidate"):
        assert_deidentified("Dana Peretz raises a cup.", Identifiers())


def test_declaring_the_name_removes_it_and_clears_the_flag() -> None:
    result = deidentify_prompt("Dana Peretz raises a cup.", Identifiers(names=("Dana Peretz",)))
    assert result.text == "<person_1> raises a cup."
    assert result.is_clean


def test_a_three_word_name_is_caught() -> None:
    found = undeclared_name_candidates("Dana Sara Peretz waves.")
    assert found == ("Dana Sara Peretz",)


def test_the_heuristic_does_not_swallow_a_clause() -> None:
    """Capped at three words, so a flagged phrase stays reviewable rather than being half the
    prompt."""
    for phrase in undeclared_name_candidates("Dana Peretz Levi Cohen Mizrahi waves."):
        assert len(phrase.split()) <= 3


def test_non_person_terms_silence_a_false_positive() -> None:
    """The escape hatch is per-caller data, not a weaker detector: a false positive costs one
    line here, a false negative costs PII with indefinite retention."""
    ids = Identifiers(non_person_terms=("Rosh Hashana",))
    result = deidentify_prompt("A Rosh Hashana table is set.", ids)
    assert result.is_clean
    assert "Rosh Hashana" in result.text  # exempted, not replaced


def test_a_stopword_prefix_is_trimmed_rather_than_reported() -> None:
    """"The Kiddush cup" should flag on `Kiddush`, not on `The Kiddush` — otherwise the caller
    has to exempt a phrase that starts with an article."""
    assert undeclared_name_candidates("The Kiddush Cup is raised.") == ("Kiddush Cup",)


def test_sentence_starts_and_single_words_do_not_flag() -> None:
    """The reference prompts are full of these: 'A white visitor coat...', 'No dissolve.',
    'Everyone stays in motion.' A detector that fired on them would be unusable."""
    text = (
        "A white visitor coat sweeps across the lens. Everyone stays in motion. "
        "No dissolve, no hold on the final frame."
    )
    assert undeclared_name_candidates(text) == ()


def test_the_reference_prompt_stays_clean_with_declared_identifiers() -> None:
    assert deidentify_prompt(REFERENCE_PROMPT, IDENTIFIERS).is_clean


# -- extra_terms get their own placeholder class ------------------------------ #


def test_a_venue_is_a_term_not_a_person() -> None:
    """Harmless for privacy, wrong for BI: "distinct people per clip" is a real ledger query and
    it would over-count every clip shot at a named venue."""
    result = deidentify_prompt(
        "The man in grey basketball t-shirt waves at Dairyco Rehovot.",
        Identifiers(
            descriptors=("man in grey basketball t-shirt",), extra_terms=("Dairyco Rehovot",)
        ),
    )
    assert "<term_1>" in result.text
    assert "<person_1>" in result.text
    assert "<person_2>" not in result.text
    assert result.person_slots == 1
    assert result.term_slots == 1


def test_person_and_term_counters_are_independent() -> None:
    result = deidentify_prompt(
        "Yossi and Dana are at Dairyco Rehovot and Dairyco Alon Tavor.",
        Identifiers(
            names=("Yossi", "Dana"), extra_terms=("Dairyco Rehovot", "Dairyco Alon Tavor")
        ),
    )
    assert result.person_slots == 2
    assert result.term_slots == 2
    assert "<person_1>" in result.text and "<person_2>" in result.text
    assert "<term_1>" in result.text and "<term_2>" in result.text


def test_a_term_is_replaced_before_a_person_descriptor() -> None:
    """A venue name can contain a word that also reads as a person descriptor. Claiming it as a
    place is the more specific statement, so terms go first."""
    result = deidentify_prompt(
        "The Chef Levi Hall is packed.",
        Identifiers(descriptors=("Chef",), extra_terms=("Chef Levi Hall",)),
    )
    assert "<term_1>" in result.text
    assert "<person_1>" not in result.text


def test_the_placeholder_prefixes_are_configurable() -> None:
    result = deidentify_prompt(
        "Yossi at Dairyco Rehovot.",
        Identifiers(names=("Yossi",), extra_terms=("Dairyco Rehovot",)),
        placeholder="subject",
        term_placeholder="place",
    )
    assert "<subject_1>" in result.text
    assert "<place_1>" in result.text


def test_person_terms_and_term_terms_partition_all_terms() -> None:
    ids = Identifiers(descriptors=("man in a red shirt",), names=("Yossi",), extra_terms=("Hall",))
    assert set(ids.person_terms()) == {"man in a red shirt", "Yossi"}
    assert set(ids.term_terms()) == {"Hall"}
    assert set(ids.all_terms()) == set(ids.person_terms()) | set(ids.term_terms())


def test_person_terms_are_ordered_longest_first() -> None:
    ids = Identifiers(descriptors=("man", "man in grey basketball t-shirt"))
    assert ids.person_terms()[0] == "man in grey basketball t-shirt"
