"""Offline tests: the LLM is replaced with a scripted fake, so no API key needed."""

import asyncio

import anthropic
import pytest

from director.ingest import Corpus, ImageSource, TextChunk, text_chunks
from director.planner import (
    DirectionBrief, DirectorPlanner, LexiconResult, ModuleSegments, Outline, TranslatedModule,
    _corpus_prefix, storyboard_markdown,
)
from vf_contracts import LexiconEntry, Template


def test_output_schemas_transform_for_structured_outputs():
    for model in (Outline, ModuleSegments, LexiconResult, TranslatedModule):
        schema = anthropic.transform_schema(model)
        assert schema["type"] == "object"
        assert schema["additionalProperties"] is False


class FakeLLM:
    usage = {}

    def __init__(self):
        self.calls = []

    async def call(self, *, prefix, task, schema, **kw):
        self.calls.append(schema.__name__)
        if schema is Outline:
            return Outline(project_title="Pump X200 Training", warnings=[], modules=[
                {"order": 1, "title": "Meet the X200", "summary": "Overview", "learning_objectives": ["a"],
                 "target_seconds": 100, "source_refs": ["D1-c1"]},
                {"order": 2, "title": "Priming", "summary": "Steps", "learning_objectives": ["b"],
                 "target_seconds": 100, "source_refs": ["D1-c1"]},
            ])
        if schema is ModuleSegments:
            words = " ".join(["word"] * 50)
            return ModuleSegments(warnings=[], segments=[
                {"order": 2, "template": "ai_showcase", "narration": f"The X200 HbA1c {words}",
                 "on_screen_title": "", "on_screen_bullets": [], "asset_id": "IMG1",
                 "motion_prompt": "slow orbit", "negative_prompt": "text", "focus_region": None,
                 "jargon": ["X200", "HbA1c"], "source_refs": ["D1-c1"]},
                {"order": 1, "template": "diagram_callout", "narration": words,
                 "on_screen_title": "Panel", "on_screen_bullets": ["a", "b", "c", "d", "e"],
                 "asset_id": "IMG99", "motion_prompt": "zoom", "negative_prompt": "",
                 "focus_region": {"x": 1.4, "y": 0.1, "w": 0.5, "h": 0.5},
                 "jargon": [], "source_refs": ["NOPE"]},
                {"order": 3, "template": "full_presenter", "narration": words,
                 "on_screen_title": "", "on_screen_bullets": [], "asset_id": None, "motion_prompt": "",
                 "negative_prompt": "", "focus_region": None, "jargon": [], "source_refs": ["D1-c1"]},
            ])
        if schema is LexiconResult:
            return LexiconResult(entries=[
                LexiconEntry(term="X200", respelling="ex two hundred", ipa="ɛks tuː ˈhʌndrəd",
                             language="en", note="model number"),
                LexiconEntry(term="Unrequested", respelling="", ipa="", language="en", note=""),
            ])
        if schema is TranslatedModule:
            return TranslatedModule(title="Titre", summary="Résumé", learning_objectives=["x"], segments=[
                {"order": i, "narration": "Bonjour X200", "on_screen_title": "", "on_screen_bullets": [],
                 "jargon": ["X200"]} for i in (1, 2, 3)])
        raise AssertionError(schema)


def corpus():
    c = Corpus(chunks=text_chunks("The X200 pump.\n\nPrime it before use.", "D1", "manual.txt"))
    c.images.append(ImageSource("IMG1", "pump.jpg", "image/jpeg", "AAAA", 100, 100, "abc"))
    return c


def test_plan_end_to_end_with_repairs():
    brief = DirectionBrief(project_title="X200", audience="nurses", tone="clinical",
                           languages=["en", "fr"], target_minutes=5)
    org_lex = [LexiconEntry(term="HbA1c", respelling="H-B-A-one-C", ipa="eɪtʃ biː eɪ wʌn siː",
                            language="en", note="lab test")]
    llm = FakeLLM()
    boards = asyncio.run(DirectorPlanner(llm).plan(corpus(), brief, org_lexicon=org_lex))

    assert set(boards) == {"en", "fr"}
    en = boards["en"]
    seg1, seg2, seg3 = en.modules[0].segments
    # Sorted & renumbered
    assert [s.order for s in en.modules[0].segments] == [1, 2, 3]
    # Unknown asset -> removed -> asset template downgraded to slide
    assert seg1.asset_id is None and seg1.template == Template.SLIDE_PRESENTER_PIP
    assert seg1.motion_prompt == "" and len(seg1.on_screen_bullets) == 4
    assert seg1.source_refs == []
    assert any("no valid source citation" in w for w in en.warnings)
    # Valid ai_showcase preserved
    assert seg2.template == Template.AI_SHOWCASE and seg2.motion_prompt == "slow orbit"
    # No presenter available -> full_presenter downgraded
    assert seg3.template == Template.SLIDE_PRESENTER_PIP
    # Lexicon: org-approved entry reused, only requested new terms kept
    terms = {e.term for e in en.lexicon}
    assert terms == {"HbA1c", "X200"}
    # Outline call happens once; known lexicon term not re-asked
    assert llm.calls.count("Outline") == 1

    fr = boards["fr"]
    assert fr.language == "fr" and fr.modules[0].title == "Titre"
    # Visual plan is shared across languages (clips reused)
    assert fr.modules[0].segments[1].asset_id == "IMG1"
    assert fr.modules[0].segments[1].narration == "Bonjour X200"
    assert "Module 1" in storyboard_markdown(en)


def test_corpus_prefix_puts_cache_breakpoint_last():
    brief = DirectionBrief(project_title="X", audience="a", tone="t")
    blocks = _corpus_prefix(corpus(), brief)
    assert blocks[-1].get("cache_control") == {"type": "ephemeral"}
    assert sum(1 for b in blocks if "cache_control" in b) == 1
    assert any(b["type"] == "image" for b in blocks)


def test_corpus_too_large_is_refused_not_truncated():
    from director.planner import CorpusTooLarge
    big = Corpus(chunks=[TextChunk("D1-c1", "x", "a" * 3_000_000)])
    with pytest.raises(CorpusTooLarge):
        _corpus_prefix(big, DirectionBrief(project_title="X", audience="a", tone="t"))
