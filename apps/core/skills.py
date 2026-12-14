"""Skill tags: a short comma-separated list, lower case, used on tasks (what is needed) and on people (what they can do)."""
from rest_framework import serializers

MAX_SKILLS, MAX_SKILL_LEN = 5, 24


def clean_skills(raw: str) -> str:
    """"Logo Design, figma ,, FIGMA" -> "logo design,figma": lower case, trimmed, no repeats, at most five short tags."""
    seen: list[str] = []
    for part in (raw or '').replace('\n', ',').split(','):
        tag = ' '.join(part.lower().split())
        if not tag:
            continue
        if len(tag) > MAX_SKILL_LEN:
            raise serializers.ValidationError(f'Each skill must be {MAX_SKILL_LEN} letters or fewer.')
        if tag not in seen:
            seen.append(tag)
    if len(seen) > MAX_SKILLS:
        raise serializers.ValidationError(f'Name at most {MAX_SKILLS} skills.')
    return ','.join(seen)


def tags(skills: str) -> list[str]:
    return [t for t in (skills or '').split(',') if t]
