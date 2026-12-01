"""Persist Director storyboards as Module/Segment rows and read them back."""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from vf_contracts import LexiconEntry, ModulePlan, SegmentPlan, Storyboard, Template

from .dispatch import visual_seed
from .models import Module, Project, PronunciationRule, Segment


def save_storyboards(db: Session, project: Project, boards: dict[str, Storyboard]) -> None:
    db.execute(delete(Module).where(Module.project_id == project.id))
    db.flush()
    warnings: list[str] = []
    for lang, sb in boards.items():
        warnings += [f"[{lang}] {w}" for w in sb.warnings]
        for m in sb.modules:
            mod = Module(project_id=project.id, language=lang, order=m.order, title=m.title,
                         summary=m.summary, learning_objectives=m.learning_objectives,
                         target_seconds=m.target_seconds)
            db.add(mod)
            db.flush()
            for s in m.segments:
                db.add(Segment(
                    module_id=mod.id, order=s.order, template=s.template.value, narration=s.narration,
                    on_screen_title=s.on_screen_title, on_screen_bullets=s.on_screen_bullets,
                    asset_label=s.asset_id, motion_prompt=s.motion_prompt, negative_prompt=s.negative_prompt,
                    focus_region=s.focus_region.model_dump() if s.focus_region else None,
                    seed=visual_seed(project.id, m.order, s.order), jargon=s.jargon,
                    source_refs=s.source_refs))
        _save_lexicon(db, project, lang, sb.lexicon)
    project.director_warnings = warnings
    project.storyboard_version += 1


def _save_lexicon(db: Session, project: Project, lang: str, entries: list[LexiconEntry]) -> None:
    org_rules = {r.term.lower(): r for r in db.scalars(select(PronunciationRule).where(
        PronunciationRule.org_id == project.org_id, PronunciationRule.project_id.is_(None),
        PronunciationRule.language == lang)).all()}
    existing = {r.term.lower(): r for r in db.scalars(select(PronunciationRule).where(
        PronunciationRule.project_id == project.id, PronunciationRule.language == lang)).all()}
    for e in entries:
        key = e.term.lower()
        if key in org_rules and org_rules[key].approved:
            continue  # already approved for this client; nothing to sign off
        if key in existing:
            continue  # keep client edits from a previous Director run
        db.add(PronunciationRule(org_id=project.org_id, project_id=project.id, language=lang, term=e.term,
                                 respelling=e.respelling, ipa=e.ipa, note=e.note, source="director"))


def load_storyboard(project: Project, language: str) -> Storyboard:
    modules = []
    for m in project.modules:
        if m.language != language:
            continue
        modules.append(ModulePlan(
            order=m.order, title=m.title, summary=m.summary, learning_objectives=m.learning_objectives,
            target_seconds=m.target_seconds,
            segments=[SegmentPlan(order=s.order, template=Template(s.template), narration=s.narration,
                                  on_screen_title=s.on_screen_title, on_screen_bullets=s.on_screen_bullets,
                                  asset_id=s.asset_label, motion_prompt=s.motion_prompt,
                                  negative_prompt=s.negative_prompt, focus_region=s.focus_region,
                                  jargon=s.jargon, source_refs=s.source_refs) for s in m.segments]))
    return Storyboard(project_title=project.name, language=language, audience=project.brief.audience,
                      total_target_seconds=project.brief.target_minutes * 60, modules=modules,
                      warnings=project.director_warnings)
