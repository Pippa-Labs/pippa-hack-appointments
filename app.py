"""Appointment Booker: an example app that acts for people (docs/ACTION_APPS.md).

It books an appointment with one of the pretend providers in Pippa's booking
sandbox (a hairdresser, a physio, a dentist, a vet), and cancels one:

  1. It finds the provider. A provider the person names is found in the
     sandbox's list. Otherwise it looks for one of the right kind in the city
     or area the person names (the `city` input), and asks "Which town or
     area?" when they name none. A lookup carries none of the person's
     details: the person's saved town is never used, and a `$pippa`
     reference in a lookup would be refused (`reference_in_lookup`).
  2. It reads the provider's free slots for that service and day.
  3. It proposes the appointment with `call.actions.propose(...)`, with the
     person's name and email as references. Your app never sees a person's
     details, and they only ever leave Pippa inside a request the person
     confirmed on Pippa's card: nothing is sent until they press Confirm.

`ConsentNeeded` is never caught: it goes up to Pippa, which shows the card and
runs the question again.

Logic only: it uses none of Pippa's AI models.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from pippa_agentapp_sdk import AgentAppError, Call, Manifest, Result, load_manifest_file, validate_manifest

MANIFEST_PATH = Path(__file__).with_name("manifest.yaml")

#: The one service this app talks to: exactly the host under `destinations`.
SANDBOX = "https://sandbox.getpippa.ai"
LONDON = ZoneInfo("Europe/London")
DAYS_AHEAD = 60
OTHER_TIMES = 6
#: The most of a typed town or area the app sends or repeats.
MAX_PLACE_CHARS = 60

#: What people say, and what it means in the sandbox: (provider kind, service id).
SERVICES = {
    "haircut": ("hairdresser", "haircut"),
    "hair cut": ("hairdresser", "haircut"),
    "hair": ("hairdresser", "haircut"),
    "cut": ("hairdresser", "haircut"),
    "trim": ("hairdresser", "haircut"),
    "hairdresser": ("hairdresser", "haircut"),
    "colour": ("hairdresser", "colour"),
    "color": ("hairdresser", "colour"),
    "hair colour": ("hairdresser", "colour"),
    "physio": ("physio", "assessment"),
    "physiotherapy": ("physio", "assessment"),
    "physiotherapist": ("physio", "assessment"),
    "assessment": ("physio", "assessment"),
    "physio follow up": ("physio", "follow_up"),
    "follow up": ("physio", "follow_up"),
    "dentist": ("dentist", "check_up"),
    "dental": ("dentist", "check_up"),
    "check up": ("dentist", "check_up"),
    "checkup": ("dentist", "check_up"),
    "dental check up": ("dentist", "check_up"),
    "hygiene": ("dentist", "hygiene"),
    "hygienist": ("dentist", "hygiene"),
    "vet": ("vet", "consultation"),
    "vets": ("vet", "consultation"),
    "veterinary": ("vet", "consultation"),
}
#: The words for each kind of provider, for the sentences.
KIND_WORDS = {"hairdresser": "hairdresser", "physio": "physio", "dentist": "dentist", "vet": "vet"}

_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_TIME = re.compile(r"^([01][0-9]|2[0-3]):([0-5][0-9])$")
_REFERENCE = re.compile(r"^[A-Z]{3}-[A-Z0-9]{5}$")
_APOSTROPHES = ("'", chr(0x2019), chr(0x2018))


class MissingDetail(AgentAppError):
    """Something the appointment needs is not in the message. The sentence says what to type."""

    user_message = "What is the appointment for, on which day and at what time?"
    retryable = False


class UnknownProvider(AgentAppError):
    user_message = "I couldn't find that provider in Pippa's booking sandbox."
    retryable = False


class CannotBook(AgentAppError):
    user_message = "That provider can't take that appointment."
    retryable = False


class SandboxUnavailable(AgentAppError):
    user_message = "The booking service isn't answering just now. Try again in a moment."
    retryable = True


def _said(error_class: type[AgentAppError], sentence: str, log: str) -> AgentAppError:
    """An error whose `user_message` is `sentence`. `log` goes to the logs: never the person's words."""
    error = error_class(log)
    error.user_message = sentence
    return error


class App:
    """Finds, books and cancels appointments with the sandbox's pretend providers."""

    def __init__(self) -> None:
        self._manifest = validate_manifest(load_manifest_file(MANIFEST_PATH))

    @property
    def manifest(self) -> Manifest:
        return self._manifest

    def handle(self, call: Call) -> Result:
        if call.outcome_id == "appointments.cancel":
            return self._cancel(call)
        return self._book(call)

    # ── booking ──────────────────────────────────────────────────────────────

    def _book(self, call: Call) -> Result:
        service_said = _text(call.inputs.get("service"))
        provider_said = _text(call.inputs.get("provider"))
        where = _text(call.inputs.get("city"))[:MAX_PLACE_CHARS]
        day = _text(call.inputs.get("date"))
        at = _text(call.inputs.get("time"))

        # Every input is checked before anything is looked up or asked for.
        wanted = SERVICES.get(_fold(service_said)) if service_said else None
        if not provider_said and not service_said:
            raise _said(MissingDetail, "What is the appointment for? Say a haircut, a physio, a dentist or a "
                                       "vet, or name the provider.", "no service or provider")
        if not provider_said and wanted is None:
            raise _said(MissingDetail, f"I can book a haircut, a physio, a dentist or a vet, not "
                                       f"{service_said[:40]}. Which one?", "service not known")
        if not day:
            raise _said(MissingDetail, "Which day? Say a date, such as 2026-12-24.", "no date")
        booking_day = self._check_day(call, day)
        if at and not _TIME.match(at):
            raise _said(MissingDetail, "What time? Say one such as 10:30.", "time unreadable")
        if at and at[-2:] not in ("00", "30"):
            raise _said(CannotBook, "Appointments here start on the hour or the half hour, such as 10:00 or "
                                    "10:30.", "time not on a half hour")
        if not provider_said and not where:
            # A lookup never carries the person's details, not even their saved
            # town: the app asks where to look.
            raise _said(MissingDetail, "Which town or area should I look in? Say one, such as London, or name "
                                       "the provider.", "no city or provider")

        if provider_said:
            provider = self._named_provider(call, provider_said)
            service = _service_at(provider, service_said, wanted)
        else:
            kind, service_id = wanted
            # The place the person typed, as text: nothing of theirs from Pippa.
            nearby = self._providers(call, {"kind": kind, "city": where})
            if not nearby:
                return self._none_nearby(call, kind, service_id, booking_day, where)
            provider = nearby[0]
            service = next((s for s in provider.get("services", []) if s.get("id") == service_id), None)
            if service is None:
                raise SandboxUnavailable("a provider found for a service does not list it")

        free = self._free_times(call, provider, service, booking_day)
        base = {"provider": provider["name"], "service": service["name"], "date": booking_day.isoformat()}
        when = _pretty(booking_day)
        if not free:
            return Result(data={**base, "status": "fully_booked", "free_times": []},
                          narrative=(f"{provider['name']} has no free time for a {service['name'].lower()} on "
                                     f"{when}: it is fully booked that day."))
        if not at:
            shown = free[:OTHER_TIMES * 2]
            return Result(data={**base, "status": "pick_a_time", "free_times": shown},
                          narrative=(f"{provider['name']} can fit a {service['name'].lower()} in on {when} at "
                                     f"{_listed(shown)}. Which time would you like?"))
        if at not in free:
            shown = free[:OTHER_TIMES]
            return Result(data={**base, "status": "unavailable", "free_times": shown},
                          narrative=(f"{provider['name']} has no {service['name'].lower()} free at {at} on "
                                     f"{when}. It has {_listed(shown)}."))

        # References, not values: Pippa fills them in when the person confirms.
        details = call.data.require("name", "email")
        call.actions.propose(
            "book_appointment",
            path_params={"provider_id": provider["id"]},
            json={"name": details["name"], "email": details["email"], "service": service["id"],
                  "date": booking_day.isoformat(), "time": at},
        )
        return Result(
            data={**base, "status": "waiting_for_confirm", "time": at},
            narrative=(f"{provider['name']} has a {service['name'].lower()} free at {at} on {when}. Press "
                       "Confirm on the card below to book it: nothing is booked until you do."),
        )

    def _check_day(self, call: Call, day: str) -> date:
        if not _DATE.match(day):
            raise _said(MissingDetail, "Which day? Say a date, such as 2026-12-24.", "date unreadable")
        try:
            wanted = date.fromisoformat(day)
        except ValueError:
            raise _said(MissingDetail, "That date does not exist. Say another, such as 2026-12-24.",
                        "date does not exist") from None
        today = call.context.now.astimezone(LONDON).date()
        if wanted < today:
            raise _said(CannotBook, "That day has already passed. Pick a day from today onwards.", "date passed")
        if wanted > today + timedelta(days=DAYS_AHEAD):
            raise _said(CannotBook, f"Appointments here can be booked up to {DAYS_AHEAD} days ahead. Pick an "
                                    "earlier day.", "date too far ahead")
        return wanted

    def _providers(self, call: Call, params: dict) -> list[dict]:
        answer = call.http.get(f"{SANDBOX}/v1/providers", params=params)
        if not answer.ok:
            raise SandboxUnavailable(f"provider list answered {answer.status}")
        return [p for p in answer.json().get("providers", []) if isinstance(p, dict) and p.get("id")]

    def _named_provider(self, call: Call, said: str) -> dict:
        folded = _fold(said)
        providers = self._providers(call, {})
        exact = [p for p in providers if folded in (_fold(p.get("name", "")), _fold(p.get("id", "")))]
        close = exact or [p for p in providers
                          if _contains(folded, _fold(p.get("name", ""))) or _contains(_fold(p.get("name", "")), folded)]
        if not close:
            raise _said(UnknownProvider, f"I couldn't find a provider called {said[:60]} in Pippa's booking "
                                         "sandbox.", "no provider matched the name")
        return close[0]

    def _none_nearby(self, call: Call, kind: str, service_id: str, day: date, where: str) -> Result:
        """No provider of that kind in the place the person named: say where there are some."""
        elsewhere = self._providers(call, {"kind": kind})
        named = [f"{p['name']} ({p.get('city', '?')})" for p in elsewhere]
        service = next((s.get("name") for p in elsewhere for s in p.get("services", []) if s.get("id") == service_id),
                       service_id.replace("_", " ").title())
        word = KIND_WORDS.get(kind, kind)
        if not named:
            sentence = f"There is no {word} in Pippa's booking sandbox."
        else:
            sentence = (f"There is no {word} in {where} in Pippa's booking sandbox. There is "
                        f"{_listed(named)}: name one to book it there.")
        return Result(data={"status": "none_nearby", "service": service, "date": day.isoformat(),
                            "other_providers": named},
                      narrative=sentence)

    def _free_times(self, call: Call, provider: dict, service: dict, day: date) -> list[str]:
        answer = call.http.get(f"{SANDBOX}/v1/providers/{provider['id']}/slots",
                               params={"date": day.isoformat(), "service": service["id"]})
        if answer.status == 404:
            raise _said(UnknownProvider, f"{provider['name']} is no longer in Pippa's booking sandbox.",
                        "slots answered 404")
        if answer.status == 422:
            code = _code(answer)
            if code == "bad_date":
                raise _said(CannotBook, f"Pick a day from today up to {DAYS_AHEAD} days ahead.", "slots: bad_date")
            raise _said(CannotBook, f"{provider['name']} can't book a {service['name'].lower()}.",
                        f"slots refused: {code}")
        if not answer.ok:
            raise SandboxUnavailable(f"slots answered {answer.status}")
        return [s for s in answer.json().get("slots", []) if isinstance(s, str)]

    # ── cancelling ───────────────────────────────────────────────────────────

    def _cancel(self, call: Call) -> Result:
        reference = _text(call.inputs.get("reference")).upper()
        if not _REFERENCE.match(reference):
            raise _said(MissingDetail, "Which appointment? Give its reference, such as CUT-7QX2M.",
                        "no readable reference")
        call.actions.propose("cancel_appointment", path_params={"reference": reference},
                             json={"email": call.data.ref("email")})
        return Result(
            data={"status": "waiting_for_confirm", "reference": reference},
            narrative=(f"Press Confirm on the card below to cancel appointment {reference}. The practice "
                       "checks it against the email address it was booked with."),
        )


# ── small helpers ─────────────────────────────────────────────────────────────


def _text(value) -> str:
    return value.strip() if isinstance(value, str) else ""


def _fold(text: str) -> str:
    """Text for matching: lower case, no apostrophes, other punctuation as spaces, no leading "a" or "the"."""
    text = text.casefold()
    for mark in _APOSTROPHES:
        text = text.replace(mark, "")
    words = "".join(ch if ch.isalnum() else " " for ch in text).split()
    while words and words[0] in ("a", "an", "the", "my"):
        words = words[1:]
    return " ".join(words)


def _contains(haystack: str, needle: str) -> bool:
    return bool(needle) and f" {needle} " in f" {haystack} "


def _service_at(provider: dict, said: str, wanted: tuple[str, str] | None) -> dict:
    """The service the person asked for, at the provider they named."""
    services = [s for s in provider.get("services", []) if isinstance(s, dict) and s.get("id")]
    if not services:
        raise SandboxUnavailable("a provider lists no services")
    if not said:
        return services[0]
    folded = _fold(said)
    for service in services:
        if folded in (_fold(service["id"]), _fold(service.get("name", ""))):
            return service
        if wanted is not None and wanted[1] == service["id"]:
            return service
    if wanted is not None and wanted[0] == provider.get("kind"):
        return services[0]
    offered = _listed([s.get("name", s["id"]).lower() for s in services])
    raise _said(CannotBook, f"{provider['name']} offers {offered}, not {said[:40]}.", "service not offered there")


def _code(answer) -> str:
    try:
        error = answer.json().get("error", {})
    except (ValueError, AttributeError):
        return ""
    return error.get("code", "") if isinstance(error, dict) else ""


def _pretty(day: date) -> str:
    return f"{day.strftime('%A')} {day.day} {day.strftime('%B')}"


def _listed(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " or " + items[-1]
