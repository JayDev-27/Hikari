"""Short, verifiable answers that don't need a language model or personal memories."""

from __future__ import annotations

import re
from datetime import datetime

from .text.language import has_devanagari
from .tools import Detected

# Only answer standalone requests here. A question *about* a tool, creative writing,
# or a command with a second request still needs the conversation engine.
_LEAD = re.compile(
    r"^(?:(?:hey|hi|hello|नमस्ते|हैलो|ok|okay)[ ,!]+)?(?:hikari|हिकारी)?[ ,!]*"
    r"(?:(?:can|could|would|will) you |please |tell me |ज़रा |जरा )*"
)
_WEATHER = re.compile(
    r"(?:(?:what(?:'s| is)|how(?:'s| is)|check|show me|tell me) (?:the )?)?"
    r"(?:(?:today|tomorrow)(?:'s)? |current |local |live )?(?:weather|forecast|weather forecast)"
    r"(?: (?:like|today|now|right now|tomorrow|outside|this week))*"
    r"(?: (?:in|for|at) [\w\u0900-\u097f -]{1,48})?"
    r"|(?:(?:आज|कल|अभी|यहाँ|वहाँ|[\u0900-\u097f]+ में) )*(?:का )?मौसम(?: कैसा)?(?: है| होगा| रहेगा| बताओ| बताइए)?"
    r"|(?:(?:aaj|kal|abhi) )?(?:ka )?mausam(?: kaisa)?(?: hai| hoga| rahega| batao)?"
)
_REMINDER = re.compile(
    r"(?:remind me (?:to|at|about|on|tomorrow|this|next|in|after)\b|(?:set|create|add|schedule|i need) "
    r"(?:me )?(?:a )?reminder\b|mujhe (?:yaad dila|reminder)|मुझे (?:याद दिला|रिमाइंडर|reminder))"
)
_CLOCK = {
    "time": re.compile(
        r"what time is it(?: now)?|what(?:'s| is) the (?:current )?time|the time|time|"
        r"(?:अभी )?(?:कितने बजे हैं|समय क्या है|क्या समय है)|(?:abhi )?(?:time kya hai|kitne baje hain)"
    ),
    "date": re.compile(
        r"what(?:'s| is) (?:the date(?: today)?|today'?s date)|today'?s date|"
        r"आज (?:क्या तारीख है|कौन सी तारीख है)|aaj (?:ki )?date kya hai"
    ),
    "day": re.compile(r"what day is (?:it|today)|आज कौन सा दिन है|aaj kaun sa din hai"),
}
_WEEK = "सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार".split()
_MONTH = "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्तूबर नवंबर दिसंबर".split()


def standalone(text: str) -> str:
    text = " ".join(text.lower().replace("’", "'").split()).strip(" .?!।")
    return _LEAD.sub("", text).removesuffix(" please").strip(" ,")


def answer(
    text: str, language: str, found: Detected, result: dict | None = None, *, now: datetime | None = None
) -> str | None:
    """Use only completed call results. Never turn a detected intention into a success claim."""
    s = standalone(text)
    if not s or re.search(r"\b(?:and|then|also|aur|but|or|instead|don't|never)\b|[;?!]| और | मत ", s):
        return None
    hindi = language == "hi" or (language == "hinglish" and has_devanagari(text))
    mixed = language == "hinglish" and not hindi

    def say(en, hi, hinglish):
        return hi if hindi else hinglish if mixed else en

    if found.calls:
        if len(found.calls) != 1 or result is None:
            return None
        call = found.calls[0]
        if call.tool == "timer.cancel" and "cancelled" in result:
            if result["cancelled"]:
                return say("Timers cancelled.", "टाइमर बंद कर दिए।", "Timers band kar diye.")
            return say("No timers are running.", "कोई टाइमर नहीं चल रहा।", "Koi timer nahi chal raha.")
        if call.tool == "timer.set" and result.get("seconds") == call.args["seconds"]:
            seconds = result["seconds"]
            h, rest = divmod(seconds, 3600)
            m, sec = divmod(rest, 60)
            parts = [(h, "hour", "घंटे"), (m, "minute", "मिनट"), (sec, "second", "सेकंड")]
            dur = " ".join(f"{n} {u}{'s' if n != 1 else ''}" for n, u, _ in parts if n)
            local = " ".join(f"{n} {u}" for n, _, u in parts if n)
            return say(
                f"Timer started. I'll remind you in {dur}.",
                f"टाइमर शुरू हो गया। {local} बाद याद दिलाऊँगी।",
                f"Timer shuru ho gaya. {dur} baad yaad dilaungi.",
            )
        return None
    if _WEATHER.fullmatch(s):
        return say("I can't check live weather.", "मौसम की ताज़ा जानकारी नहीं है।", "Live weather available nahi hai.")
    if _REMINDER.match(s) or re.search(r"(?:मुझे )?(?:reminder|रिमाइंडर) चाहिए$|reminder chahiye$", s):
        found.asks_delay = True
        return say(
            "How long from now? I can set a timer for up to 24 hours while Hikari stays open.",
            "कितनी देर बाद? ऐप खुला रहे तो मैं २४ घंटे तक का टाइमर लगा सकती हूँ।",
            "Kitni der baad? App khula rahe toh main 24 hours tak ka timer laga sakti hoon.",
        )
    now = now or datetime.now()
    if _CLOCK["time"].fullmatch(s):
        clock = now.strftime("%I:%M %p").lstrip("0") if not hindi else now.strftime("%H:%M")
        return say(f"It's {clock}.", f"अभी {clock} बजे हैं।", f"Abhi {clock} baje hain.")
    if _CLOCK["day"].fullmatch(s):
        return say(f"It's {now:%A}.", f"आज {_WEEK[now.weekday()]} है।", f"Aaj {now:%A} hai.")
    if _CLOCK["date"].fullmatch(s):
        return say(
            f"Today is {now:%B} {now.day}, {now.year}.",
            f"आज {now.day} {_MONTH[now.month - 1]} {now.year} है।",
            f"Aaj {now.day} {now:%B} {now.year} hai.",
        )
    return None
