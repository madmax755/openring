"""Private face library and opt-in saved-reply rules."""

import math
import threading
import uuid
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import HTTPException
from pydantic import BaseModel, Field, FiniteFloat, ValidationError

from openring import config, replies, storage

MAX_PHOTO_BYTES = 8 * 1024 * 1024
MAX_PEOPLE = 50
MAX_SAMPLES = 5
# SFace cosine similarity, not a probability. Reject close runners-up, and
# require a stronger match to speak through the doorbell than to show a label.
MATCH_THRESHOLD = 0.45
REPLY_THRESHOLD = 0.55
MIN_LEAD = 0.08

type Vector = Annotated[list[FiniteFloat], Field(min_length=128, max_length=128)]


class Rule(BaseModel):
    reply_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    ring_only: bool = False
    device_id: str | None = Field(default=None, max_length=128)


class Person(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    name: str
    samples: list[Vector] = Field(min_length=1, max_length=MAX_SAMPLES)
    rule: Rule | None = None

    def public(self) -> dict[str, Any]:
        return {**self.model_dump(exclude={"samples"}), "photo_count": len(self.samples)}


class Library(BaseModel):
    enabled: bool = False
    people: list[Person] = Field(default_factory=list, max_length=MAX_PEOPLE)

    def public(self) -> dict[str, Any]:
        return {"enabled": self.enabled, "people": [person.public() for person in self.people]}

    def person(self, ident: str) -> Person:
        for person in self.people:
            if person.id == ident:
                return person
        raise HTTPException(404, "Person not found.")


_lock = threading.Lock()


def load() -> Library:
    try:
        return Library.model_validate_json(
            (config.SETTINGS_FILE.parent / "faces.json").read_bytes()
        )
    except FileNotFoundError:
        return Library()
    except OSError, ValidationError:
        raise HTTPException(500, "The face library could not be read.") from None


def modify(change: Callable[[Library], None]) -> Library:
    with _lock:
        library = load()
        change(library)
        storage.atomic_write(
            config.SETTINGS_FILE.parent / "faces.json", library.model_dump_json(), mode=0o600
        )
        return library


def embeddings(data: bytes) -> list[list[float]]:
    # Keep OpenCV and NumPy out of memory on installations that never opt in.
    from openring import face_engine  # noqa: PLC0415

    return face_engine.embeddings(data)


def match(vector: list[float], library: Library) -> tuple[Person, float] | None:
    """Rank people, not individual photos of the same person."""
    scores = [
        (person, max(math.sumprod(vector, sample) for sample in person.samples))
        for person in library.people
    ]
    scores.sort(key=lambda pair: pair[1], reverse=True)
    if not scores or scores[0][1] < MATCH_THRESHOLD:
        return None
    if len(scores) > 1 and scores[0][1] - scores[1][1] < MIN_LEAD:
        return None
    return scores[0]


def _name(library: Library, name: str, ident: str | None = None) -> str:
    cleaned = replies.normalise_name(name)
    if any(p.id != ident and p.name.casefold() == cleaned.casefold() for p in library.people):
        raise HTTPException(409, "That name is already in use. Add a photo to the existing person.")
    return cleaned


def enroll(data: bytes, *, name: str = "", ident: str | None = None) -> Library:
    vectors = embeddings(data)
    if not vectors:
        raise HTTPException(400, "No clear face found. Try a closer, well-lit photo.")
    if len(vectors) > 1:
        raise HTTPException(400, "Choose a photo showing only one face.")
    sample = vectors[0]

    def add(library: Library) -> None:
        existing = match(sample, library)
        if existing and existing[0].id != ident:
            raise HTTPException(409, f"This photo already matches {existing[0].name}.")
        if ident is None:
            if len(library.people) >= MAX_PEOPLE:
                raise HTTPException(400, f"You can save up to {MAX_PEOPLE} people.")
            library.people.append(Person(name=_name(library, name), samples=[sample]))
            return
        person = library.person(ident)
        if len(person.samples) >= MAX_SAMPLES:
            raise HTTPException(400, f"You can save up to {MAX_SAMPLES} photos per person.")
        if max(math.sumprod(sample, s) for s in person.samples) < 0.36:
            raise HTTPException(400, "This photo doesn't look like the same person.")
        person.samples.append(sample)

    return modify(add)


def update(ident: str, name: str, rule: Rule | None) -> Library:
    def edit(library: Library) -> None:
        person = library.person(ident)
        person.name = _name(library, name, ident)
        if rule is not None:
            replies.audio_path(rule.reply_id)
        person.rule = rule

    return modify(edit)


def remove(ident: str) -> Library:
    def forget(library: Library) -> None:
        library.people.remove(library.person(ident))

    return modify(forget)


def names() -> dict[str, str]:
    try:
        return {person.id: person.name for person in load().people}
    except HTTPException:
        # An unreadable library must not prevent the dashboard from connecting.
        return {}


def clear_reply(ident: str) -> None:
    def clear(library: Library) -> None:
        for person in library.people:
            if person.rule and person.rule.reply_id == ident:
                person.rule = None

    if any(p.rule and p.rule.reply_id == ident for p in load().people):
        modify(clear)
