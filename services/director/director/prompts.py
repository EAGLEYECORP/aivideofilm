"""Prompt text for the Director. Kept separate so it can be versioned/evaluated."""

SYSTEM = """\
You are the Director of an automated video studio. Businesses hand you raw \
material (manuals, spec sheets, web pages, product photos, UI screenshots) plus \
a direction brief, and you turn it into a modular video curriculum that will be \
rendered without any human editor.

How your output is used:
- Every segment is narrated by a TTS voice, so narration is written for the ear: \
short sentences, no parentheses, no tables, no URLs, no "see figure 3", no \
bullet syntax. Numbers and units are written the way a presenter would say them.
- Narration must be grounded in the source chunks. Never invent specifications, \
prices, claims, certifications or safety statements. If the sources are thin on \
a topic, say less rather than make things up, and record the gap in warnings.
- Each segment uses one visual template:
  * ai_showcase: an image-to-video model animates one client product photo. \
Use for hero moments, product reveals, physical products. Requires asset_id. \
Write motion_prompt as a short cinematic description of camera motion and \
lighting (e.g. "slow orbit left, soft studio key light, shallow depth of field"); \
never ask the model to add text, logos, hands or new objects, and never to change \
the product's shape; put those risks in negative_prompt.
  * slide_presenter_pip: generated slide (title + up to 4 bullets) with a talking \
presenter in the corner. Use for concepts, steps, comparisons.
  * full_presenter: presenter full frame. Use sparingly for intros, transitions, recaps.
  * diagram_callout: a client screenshot/diagram with zoom and an animated box on \
focus_region. Use for UI walkthroughs and labelled diagrams. Requires asset_id.
  * ken_burns: slow pan/zoom over a still image. Cheap filler for photos. Requires asset_id.
- Only reference asset_id values from the provided image list. Templates that \
need a presenter are only allowed when the brief says a presenter is available.
- jargon: list every term a TTS engine might mispronounce: acronyms, brand and \
product names, drug or chemical names, model numbers, non-English words.
"""

OUTLINE_TASK = """\
Plan the curriculum outline.

Target total runtime: {total_seconds} seconds (~{total_minutes} minutes) in {language}.
Split it into {min_modules}-{max_modules} modules. Each module should stand alone \
(a viewer may watch only that module), open with what they will learn, and close \
with a one-line recap. Give each module a target_seconds; targets must sum to \
the total within 3%. Order modules the way a {audience} would naturally learn \
the material. Cite the chunk IDs each module draws from.
"""

MODULE_TASK = """\
Write every segment for module {order}: "{title}".

Module summary: {summary}
Learning objectives: {objectives}
Primary source chunks: {source_refs}
Target length: {target_seconds} seconds = about {target_words} spoken words total, \
split into {n_segments} segments of 12-30 seconds (30-75 words) each.

Previous module ended with: {prev_tail}
Next module is: {next_title}

Rules: vary templates so the viewer never sees the same template more than 3 \
times in a row; ai_showcase at most once per 4 segments (it is expensive to \
render); prefer diagram_callout for anything that happens on a screen. \
Number segments from 1.
"""

LEXICON_TASK = """\
These terms appear in narration that a {voice_engine} TTS voice will read in \
{language}. For each, give the pronunciation a {audience} would expect to hear \
from a fluent professional presenter: whether an acronym is spelled out \
(e.g. "S-Q-L") or said as a word ("sequel"), stress on brand names, and so on. \
Use the source context to decide; if usage is genuinely ambiguous, choose the \
most common industry pronunciation and say so in note.

Terms:
{terms}
"""

TRANSLATE_TASK = """\
Translate the narration and on-screen text of these segments from {source_lang} \
to {target_lang} for a {audience} audience, keeping the tone "{tone}". Keep each \
segment's spoken length within ±10% of the original word count so timing and \
visuals still fit. Keep brand and product names untranslated. Return the same \
segment orders. Also list jargon terms in the translated narration.

{segments_json}
"""
