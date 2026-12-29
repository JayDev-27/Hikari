from hikari_core.text.language import guess_language
from hikari_core.text.sentences import SentenceSplitter
from hikari_core.text.tags import Cue, TagParser, parse_tag


def split_stream(text: str, step: int = 3, eager: bool = False) -> list[str]:
    s = SentenceSplitter(eager_first=eager)
    out: list[str] = []
    for i in range(0, len(text), step):
        out += s.feed(text[i : i + step])
    return out + s.flush()


def parse_stream(text: str, step: int = 2) -> list:
    p = TagParser()
    out: list = []
    for i in range(0, len(text), step):
        out += p.feed(text[i : i + step])
    out += p.flush()
    # merge adjacent text pieces for easier assertions
    merged: list = []
    for item in out:
        if isinstance(item, str) and merged and isinstance(merged[-1], str):
            merged[-1] += item
        else:
            merged.append(item)
    return merged


class TestSentences:
    def test_english(self):
        assert split_stream("Hi there! How are you? I'm fine.") == ["Hi there!", "How are you?", "I'm fine."]

    def test_devanagari_danda(self):
        assert split_stream("नमस्ते। आप कैसे हैं? ठीक") == ["नमस्ते।", "आप कैसे हैं?", "ठीक"]

    def test_abbreviation_and_initials_dont_split(self):
        assert split_stream("Dr. Rao met J. K. Smith today. Nice.") == ["Dr. Rao met J. K. Smith today.", "Nice."]

    def test_decimal_numbers_dont_split(self):
        assert split_stream("It costs 2.5 lakh. Okay?") == ["It costs 2.5 lakh.", "Okay?"]

    def test_newline_splits(self):
        assert split_stream("First line\nSecond line") == ["First line", "Second line"]

    def test_closing_quote_stays_with_sentence(self):
        assert split_stream('She said "wow!" Then left.') == ['She said "wow!"', "Then left."]

    def test_long_sentence_is_cut_at_a_comma(self):
        text = ("word " * 30).strip() + ", " + ("more " * 30).strip() + "."
        parts = split_stream(text)
        assert len(parts) == 2 and parts[0].endswith(",")
        assert all(len(p) <= 220 for p in parts)

    def test_eager_first_chunk_cuts_at_comma_once(self):
        parts = split_stream("Aaj hum kuch special banate hain, maybe paratha, ya chicken. Theek hai?", eager=True)
        assert parts == ["Aaj hum kuch special banate hain,", "maybe paratha, ya chicken.", "Theek hai?"]

    def test_eager_first_chunk_cuts_long_unpunctuated_opening_at_a_word(self):
        text = "So I was thinking we could go for a long walk by the river and then get dinner. Okay?"
        parts = split_stream(text, eager=True)
        assert parts[0] == "So I was thinking we could go for a long walk"
        assert len(parts[0]) <= 48 and parts[1].startswith("by the river")
        assert parts[-1] == "Okay?"

    def test_eager_short_reaction_is_its_own_chunk(self):
        assert split_stream("Oh, nice! Let's go then.", eager=True) == ["Oh, nice!", "Let's go then."]
        first = split_stream("Hmm, let me think about that one, okay.", eager=True)[0]
        assert first == "Hmm,"
        assert split_stream("Aww, you're cooking! Yum.", eager=True)[0] == "Aww, you're cooking!"

    def test_eager_one_or_two_word_reaction_before_a_comma_is_its_own_chunk(self):
        # The opening word is usually cached, so her voice starts while the rest is synthesised.
        parts = split_stream("Oh, let's make something delicious!", eager=True)
        assert parts == ["Oh,", "let's make something delicious!"]
        assert split_stream("Arre haan, batao kaisi hai wo meeting?", eager=True)[0] == "Arre haan,"
        assert split_stream("अरे, यह तो बहुत बढ़िया है।", eager=True)[0] == "अरे,"
        # Three short words before the comma are not a reaction: wait for the soft minimum as before.
        assert split_stream("So I think, maybe we go.", eager=True)[0] == "So I think,"
        assert split_stream("I do, yes. Fine.", eager=True)[0] == "I do, yes."
        # Only the first chunk is eager.
        assert split_stream("Okay. Oh, and then.", eager=True) == ["Okay.", "Oh, and then."]

    def test_eager_never_cuts_inside_numbers(self):
        assert split_stream("That will be 10,000 rupees only. Ok.", eager=True) == [
            "That will be 10,000 rupees only.",
            "Ok.",
        ]


class TestTags:
    def test_exact_tags_any_bracket(self):
        assert parse_tag("[joy]") == Cue("emotion", "joy")
        assert parse_tag("<wave>") == Cue("gesture", "wave")
        assert parse_tag("[nod]") == Cue("gesture", "nod")
        assert parse_tag("[shy:0.6]") == Cue("emotion", "shy", 0.6)
        assert parse_tag("[teasing:3]") == Cue("emotion", "teasing", 1.0)
        assert parse_tag("<head tilt>") == Cue("gesture", "head_tilt")

    def test_aliases_and_unknown(self):
        assert parse_tag("[Mischievous smile]") == Cue("emotion", "teasing")
        assert parse_tag("<blushes>") == Cue("emotion", "shy")
        assert parse_tag("<twirls hair>") is None
        assert parse_tag("[1, 2]") is None

    def test_stream_split_across_tokens(self):
        out = parse_stream("[joy] Hi! <wave> Kaise ho? [teasing:0.8]")
        assert out == [
            Cue("emotion", "joy"),
            " Hi! ",
            Cue("gesture", "wave"),
            " Kaise ho? ",
            Cue("emotion", "teasing", 0.8),
        ]

    def test_unknown_tags_and_actions_removed(self):
        assert parse_stream("Hello <twirls hair> *smiles* there [sighs]!") == ["Hello   there !"]

    def test_think_block_removed(self):
        assert parse_stream("<think>plan the reply</think>Hi!") == ["Hi!"]

    def test_brackets_in_prose_kept(self):
        assert parse_stream("Pick [1, 2] or 3") == ["Pick [1, 2] or 3"]

    def test_unclosed_bracket_released_on_flush(self):
        assert parse_stream("price < 5") == ["price < 5"]

    def test_emphasis_kept_and_stage_directions_removed(self):
        cases = [
            ("I do *not* think so.", ["I do not think so."]),
            ("I *really* love it.", ["I really love it."]),
            ("5*3 is 15", ["5*3 is 15"]),
            ("*smiles* Hi", [" Hi"]),
            ("*tilts head*", []),
            ("*smiles softly*", []),
        ]
        for raw, expected in cases:
            assert TagParser().feed(raw) == expected
            assert parse_stream(raw, step=1) == expected
            assert parse_stream(raw, step=2) == expected

    def test_asterisk_emphasis_and_arithmetic_edge_cases(self):
        assert parse_stream("*Not* a chance! *Really?* Yes!", step=1) == ["Not a chance! Really? Yes!"]
        assert parse_stream("I am *happy* to help, *not* *mad*!", step=1) == ["I am happy to help, not mad!"]
        assert parse_stream("I **really** love it.", step=1) == ["I really love it."]
        assert parse_stream("5 * 3 is 15", step=1) == ["5 * 3 is 15"]
        assert parse_stream("5*3 + 4*2 = 23, *not* 8.", step=1) == ["5*3 + 4*2 = 23, not 8."]
        assert parse_stream("I got *5* stars!", step=1) == ["I got 5 stars!"]
        assert parse_stream("Main *bilkul* theek hoon!", step=1) == ["Main bilkul theek hoon!"]
        assert parse_stream("That *looks* good!", step=1) == ["That looks good!"]

    def test_stage_directions_edge_cases(self):
        assert parse_stream("Hi! *looks away* Nothing.", step=1) == ["Hi!  Nothing."]
        assert parse_stream("Wait *tilts head* what?", step=1) == ["Wait  what?"]
        assert parse_stream("*softly smiles* Good morning.", step=1) == [" Good morning."]
        assert parse_stream("She answered, *smiling softly*, okay.", step=1) == ["She answered, , okay."]
        assert parse_stream("<think>plan</think>*smiles* Hi!", step=1) == [" Hi!"]
        assert parse_stream("[joy] *tilts head*", step=1) == [Cue("emotion", "joy"), " "]
        assert parse_stream("Hi *raises her hand* there.", step=1) == ["Hi  there."]
        assert parse_stream("Hello *smiling* there.", step=1) == ["Hello  there."]
        # Opening stage directions in Hindi, Hinglish, and English multi-word/single-action forms
        assert parse_stream("*हँसती है* अच्छा!", step=1) == [" अच्छा!"]
        assert parse_stream("*muskurati hai* Haan!", step=1) == [" Haan!"]
        assert parse_stream("*wags tail* Hi!", step=1) == [" Hi!"]
        assert parse_stream("*sings* la la", step=1) == [" la la"]
        assert parse_stream("*thinks for a moment* Hmm", step=1) == [" Hmm"]
        assert parse_stream("*excited* Let's go!", step=1) == [" Let's go!"]
        assert parse_stream("*Never* again! *Really* true.", step=1) == ["Never again! Really true."]
        assert parse_stream("I mean *point*, not line.", step=1) == ["I mean point, not line."]
        assert parse_stream("*<think>private plan</think>*Hi.", step=1) == ["Hi."]
        assert parse_stream("*Hello [joy]*", step=1) == ["Hello ", Cue("emotion", "joy")]
        assert parse_stream("5* 3", step=1) == ["5* 3"]
        assert parse_stream("5 *3", step=1) == ["5 *3"]
        raw79 = "5 *" + " " * 79 + "3"
        raw80 = "5 *" + " " * 80 + "3"
        assert TagParser().feed(raw79) == [raw79]
        assert parse_stream(raw79, step=1) == [raw79]
        assert TagParser().feed(raw80) == ["5 " + " " * 80 + "3"]
        assert parse_stream(raw80, step=1) == ["5 " + " " * 80 + "3"]


class TestLanguage:
    def test_hima_tags(self):
        from hikari_core.text.language import hima_language

        assert hima_language("hindi", "नमस्ते हिकारी आज मौसम कैसा है") == "hi"
        assert hima_language("hindi", "यार कल मेरी meeting है मुझे reminder चाहिए") == "hinglish"
        assert hima_language("english", "hi how are you") == "en"
        assert hima_language(None, "hello there friend") == "en"
        assert hima_language("tamil", "") == "unknown"

    def test_strip_foreign_words(self):
        from hikari_core.text.language import strip_foreign_words

        assert strip_foreign_words("hi சொல்லi can you remind me at 10") == "hi can you remind me at 10"
        assert strip_foreign_words("it's fine") == "it's fine"
        # accented Latin letters are Latin: names and loanwords stay
        assert strip_foreign_words("a café with Beyoncé is naïve") == "a café with Beyoncé is naïve"
        assert strip_foreign_words("hello привет नमस्ते world") == "hello world"

    def test_hima_tags_across_long_utterance_windows(self):
        """Over 30 s, each window has its own tag: an English window followed by a Hindi one is not English."""
        from hikari_core.text.language import hima_language

        mixed = "so tell me about the trip कल हम दिल्ली गए थे"
        assert hima_language(["english", "hindi"], mixed) == "hinglish"
        assert hima_language(["hindi", "hindi"], "नमस्ते आज मौसम अच्छा है") == "hi"
        assert hima_language(["english", "english"], "first part second part") == "en"
        assert hima_language(["english", None], "hello there friend") == "en"
        assert hima_language([], "") == "unknown"

    def test_scripts(self):
        assert guess_language("नमस्ते, कैसे हो?") == "hi"
        assert guess_language("Hello, how are you?") == "en"
        assert guess_language("Aaj ka plan kya hai yaar?") == "hinglish"
        assert guess_language("123 !!") == "unknown"

    def test_ambiguous_english_hinglish_words(self):
        assert guess_language("What's the main idea?") == "en"
        assert guess_language("The main reason is cost") == "en"
        assert guess_language("My main worry is money") == "en"
        assert guess_language("Can you hum it?") == "en"
        assert guess_language("main ghar ja raha hoon") == "hinglish"
        assert guess_language("main theek hoon") == "hinglish"


class TestLanguageRules:
    def test_english_turns_get_an_english_reminder(self):
        from hikari_core.pipeline import language_hint

        hint = language_hint("en", "tell me a short joke", "hinglish")
        assert hint and "English only" in hint and "Hinglish" in hint
        assert language_hint("en", "tell me a short joke", "hi")
        # an English (or unset) default needs no reminder
        assert language_hint("en", "tell me a short joke", "en") is None
        assert language_hint("en", "tell me a short joke") is None
        # too short to call: the character's default decides
        assert language_hint("en", "hmm", "hinglish") is None
        assert language_hint("en", "ok cool", "hi") is None

    def test_default_language_only_decides_unclear_turns(self):
        from hikari_core.prompt import system_prompt

        p = system_prompt("You are Hiyori.", "Hiyori", "hinglish")
        assert "Reply in the language the user just used" in p
        assert "When you can't tell which language the user used, reply in Hinglish" in p
        assert "Hinglish in Latin letters. Reply in Hinglish" not in p


def test_first_strong_stop_does_not_wait_for_the_next_token():
    s = SentenceSplitter()
    assert s.feed("Oh, wow!") == ["Oh, wow!"]
    assert s.feed(" Two more.") == []
    assert s.flush() == ["Two more."]
    assert SentenceSplitter().feed("नमस्ते।") == ["नमस्ते।"]
