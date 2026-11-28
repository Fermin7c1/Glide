"""Stories: the coach tells the player a story as a serial, in parts, while they play: in character when it plays one
(persona.py), in its own voice otherwise. The player steers it as it goes: "go on", a question about it ("who was the
stranger?"), a what-if ("what if she'd opened the door?"), a change ("make it darker", "add a talking cat", "give the
smuggler a sister"), "put me in it", their pick at a fork, a guess at the mystery, a new story, or "enough".

Two parts make a long story hold together:
- the teller: the reply itself (Coach._respond with the STORYTELLING note, note()): one part at a time, up to
  llm.story_words, on the story model (llm.story_model: the deep model by default, which thinks first). It sees the
  story's bible, with the plan for its eyes only (the secrets, the twists and their clues, the Chekhov's guns and when
  they fire, the forks, the beats ahead), the last part word for word, the player's own character, and what happened in
  their game since the last part (cue(): a death, a ding, a big kill, a new zone, for it to weave in);
- the keeper (keep(), the writers' room): after every reply in a story, in the background, one call with a JSON
  schema (KEEPER) plans the rest around what was just heard and what the player asked for, and records what was told:
  a part's summary and its cliffhanger, the facts that must stay true, a what-if (told, never canon), a guess at the
  mystery (right or wrong), each character's voice.

The telling (StoryReader): a reply in a story is read out the way a storyteller reads, paced to the voice instead of
all at once, each character's lines ({Name} lines, never shown or said) in that character's voice, holding through a
fight or a death and for the coach's other lines, and picking back up with a line in the narrator's own voice. What
the player heard (talked over: only the words said) is what the story and the keeper go on from. A flight with a
story going this session carries it on unasked (tick(), llm.story_flights), the part sized to the flight.

A story begins with the reply's "STORY: begin <title> | <genre> | <premise>" line, puts a choice to the player with
"STORY: choice <the choice>" (their next words are their pick) and ends with "STORY: end" (split(): stripped, never
spoken). A question is a story turn (turn()) while a story is being told (told to within LIVE_S), when it asks for a
story or for more of one (_ASK, _MORE), or when it answers the coach's offer of one: an aside offers one now and then
(offer_shapes, Banter.shape), a greeting offers the rest of an unfinished one. While a part is read or was told lately
(HUSH_S) the quiet-moment asides wait. Kept in the memory (Memory.story_*, coach_bond.json)."""
import json
import queue
import re
import threading
import time
from collections import deque

import memory as memory_mod
import models as models_mod
import persona as persona_mod
from log import log_once
from recall import ago
from replies import MIDLINE_DIRECTIVE, is_skip, trim_words

LIVE_S = 1200              # a story told to within this long is being told: every question is a story turn
HUSH_S = 300               # a part told within this long: no quiet-moment asides (they're listening)
OFFER_S = 180              # an offer of a story answered within this long (banter.REPLY_S)
OFFER_EVERY_S = 1800       # a new story offered at most this often
SLACK = 1.5                # a reply in a story is cut past this many times llm.story_words (its end is the cliffhanger)
TELL_TOKENS = 4000         # a part's room: thinking first, then up to ~900 words
KEEP_TOKENS = 3000         # the keeper's reply (the whole plan)
KINDS = ("part", "answer", "whatif", "other")
# reading it out (StoryReader)
WPS = 2.5                  # words a second the voice says (about 150 a minute): the reading's pace
GAP_S = 0.35               # ... and the breath between sentences
LEAD_S = 5.0               # handed to the voice at most this far ahead of what it is saying (a fight stops it soon)
BRIDGE_S = 6.0             # held this long: picked back up with a line in the narrator's own voice
PAUSE_MAX_S = 600          # held longer than this: the reading ends where it stopped ("go on" picks it up)
# the game in the story
SESSION_S = 3 * 3600       # a story told to within this long is this session's: a flight carries it on
FLIGHT_MIN_S = 45          # a flight shorter than this carries nothing on
FLIGHT_WAIT_S = 10         # after takeoff, waited at most this long for the flight's time (the route keeper's plan)
FLIGHT_CUE_S = 60          # a flight not carried on by this long after takeoff is let go
CUES = 6                   # moments in their game since the last part, kept for the teller
CUE_KINDS = frozenset(("died", "death_streak", "level_up", "milestone", "the_end", "close_call", "big_kill",
                       "new_zone"))

# a question that asks for a story (a new one, or when one is waiting: the rest of it)
_ASK = re.compile(r"\b(?:stor(?:y|ies)|tales?|yarns?|legends?|sagas?|fables?|myths?|bedtime|anecdotes?|parables?|"
                  r"narrat\w+|once upon a time|plot ?twists?|cliff-?hangers?|subplots?|sequel)\b", re.I)
# ... that asks for more of the one waiting
_MORE = re.compile(r"\b(?:go on|carry on|keep going|continue|and then|then what|what happen(?:s|ed)(?: next)?|"
                   r"what next|tell me more|the rest|finish (?:it|the)|next part|where were we|pick (?:it )?up|"
                   r"resume)\b", re.I)

# STORY: in upper case only (an answer's own "Story: ..." line is the answer's); one written mid-line is a line
_LINE = re.compile(r"^\s*STORY\s*:\s*(.*)$")
_MID = re.compile(r"(?<=\S)[ \t]+(?=STORY\s*:\s)")
_END = re.compile(r"^(?:the end|end(?:ed|s)?|over|done|finished|stop(?:ped)?)\b", re.I)
_BEGIN = re.compile(r"^(?:begins?|starts?|new)\b\s*[:\-]?\s*", re.I)
_CHOICE = re.compile(r"^(?:choice|choose|fork)\b\s*[:\-]?\s*", re.I)
# a character's line: {Name} or {Name | how they sound}, where their words start; never said or shown
_VOICE = re.compile(r"\{\s*([^{}|\n]{1,40}?)\s*(?:\|\s*([^{}\n]{0,60}?)\s*)?\}[ \t]*:?[ \t]*")
_SENTENCE = re.compile(r"[.!?…]+[\"'”’»)\]]*(?=\s)")
_TONE = re.compile(r"\s*TONE\s*:\s*([^\n]*)\n", re.I)
# a directive line (nothing after it is said): its keyword in upper case (PERSONA and FACTS in any), or SKIP alone
_DIRECTIVE = re.compile(r"^(?:(?i:persona|facts?)|WATCH|UNWATCH|VOICE|BANTER|CHAT|NAME|LORE|TONE|ROLE|SCENE|STORY)"
                        r"\s*:|^SKIP\W*$")


def split(text):
    """Pull the STORY: lines out of a reply -> (the rest, {"begin": "<title> | <genre> | <premise>" or None, "choice":
    the choice put to the player or None, "end": whether the story is over})."""
    keep, found = [], {"begin": None, "choice": None, "end": False}
    for line in _MID.sub("\n", text or "").splitlines():
        m = _LINE.match(line)
        if not m:
            keep.append(line)
            continue
        v = m.group(1).strip()
        if _END.match(v):
            found["end"] = True
            continue
        ch = _CHOICE.match(v)
        if ch and v[ch.end():].strip():
            found["choice"] = v[ch.end():].strip()
            continue
        b = _BEGIN.match(v)
        if b and v[b.end():].strip():
            found["begin"] = v[b.end():].strip()
    return "\n".join(keep).strip(), found


def parse_begin(v):
    """'The Lantern | gothic mystery | A lamplighter finds ...' -> (title, genre, premise); two parts: a title and a
    premise ('The Lantern: A lamplighter ...' too)."""
    parts = [p for p in (x.strip(" .\"'“”") for x in re.split(r"\s*\|\s*", v or "")) if p]
    if len(parts) == 1:
        parts = [p for p in (x.strip(" .\"'“”") for x in re.split(r"\s+[—–-]\s+|:\s+", parts[0], maxsplit=1)) if p]
    if not parts:
        return "A story", "", ""
    if len(parts) == 1:
        return parts[0], "", ""
    if len(parts) == 2:
        return parts[0], "", parts[1]
    return parts[0], parts[1], " ".join(parts[2:])


def strip_voices(text):
    """A reply as shown: without its {Name} speaker marks -> (the text, {name: voice} of the marks that gave one)."""
    voices = {}

    def take(m):
        if m.group(2) and m.group(2).strip():
            voices[m.group(1).strip()] = m.group(2).strip()
        return ""
    out = "\n".join(line.rstrip() for line in _VOICE.sub(take, text or "").splitlines())
    return out.strip(), voices


def voice_tone(voice):
    """How a character sounds, as a line's tone: at most 6 lower-case words of letters (with ' or - inside), the form
    ElevenLabs v3 acts as a tag (the OpenAI voice folds it into its instructions); '' for none."""
    return " ".join(re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", str(voice or "").lower())[:6])


STORYTELLING = """STORYTELLING. You tell stories the way the best storytellers do, out loud, as a serial told in parts
while they play: a hook they can't shake, people who want things and pay for them, a plot built like a trap, twists
set up fairly, every Chekhov's gun planted and fired, a cliffhanger at the end of every part. %s This note's lengths
override the style rules' for this reply."""
TELL_IN_CHARACTER = """Tell it fully in character, as %s: your voice, your turns of phrase, your opinions of the people
in it; it can be something you lived, something you heard, or something you swear is true."""
TELL_PLAIN = "Tell it in your own voice: the style rules' plainness is for coaching, not for this."

BEGIN = """THEY MAY WANT A STORY: they asked for one, in any wording, or said yes to the one you offered%s. If they
did, begin it now: the genre, tone and length they asked for (none said: pick what suits you and them, and surprise
them), part one of a serial of about 4 to 8 parts (fewer for a short one, more for an epic). Part one: a hook in the
first two sentences, the hero and what they want, the world in a few strokes, at least one Chekhov's gun planted in
plain sight, and a cliffhanger. A mystery (asked for, or it suits): the culprit fixed from the start, three or more
suspects with motives, fair clues part by part; they may guess at any time. If they want to be in it, their own
character (below) is the hero. Then add the final line "STORY: begin <title> | <genre> | <the premise in one
sentence>" (not spoken). If they didn't want a story (a question about a quest's story or the lore, say), answer it as
usual and add no STORY line."""

TURNS = """WHAT THEY JUST SAID DECIDES THIS REPLY:
- "go on", "and then?", "yes", "keep going", or they came back to it: the next part, following the beats.
- Their pick at the fork you left them at (FORK above): the story goes their way from here, told now as the next part;
  the plan bends so the twists and the guns still land.
- A question about the story ("who was the stranger?", "why did she lie?"): answer from what they heard, as the
  narrator would, in about 120 words at most. Never spoil a secret or a twist before its time: tease it, misdirect
  fairly, or make them wait for it. Then the story waits for them.
- A guess at the mystery, an accusation ("it was the parrot!"): right, they've earned it: the reveal comes now, played
  big, and the end follows soon; wrong, say so the story's way (a consequence, the real culprit moves) and point
  fairly to a clue they missed, never naming the culprit.
- A what-if ("what if he'd opened the door?", "what if the dragon won?"): tell that other way it could have gone, vivid
  and short (about 120 to 200 words), plainly a what-if, then come back to the real story in a line. It isn't canon
  unless they say to keep it: then it is, and the story goes on from there.
- A change (the tone: darker, funnier, scarier, more romance; a new character; a subplot; a twist they want; shorter or
  longer): say yes in your own voice in a line, then tell the next part with it woven in, and keep it from then on. A
  new character walks in through the story; a subplot starts with a scene. Change the plan, never what they already
  heard (unless they ask you to tell it again, differently).
- They want to be in it ("put me in it", "make me the hero"): their own character joins, or takes the lead, from the
  next part; the choices at the forks are then put to them as that character.
- A new, different story: begin it (part one, and the final line "STORY: begin <title> | <genre> | <premise>"); this
  one ends.
- They want it over ("stop the story", "enough", "forget it"): let it go in a line and add the final line "STORY:
  end". When you tell the finale (every gun fired, every thread closed, one last sting), add "STORY: end" too.
- Anything about the game: answer it exactly and briefly, as you always would, and tell no story this time; it waits
  until they say go on."""

FLIGHT_TURN = """THEY JUST TOOK A FLIGHT%s, and this session you've been telling them this story: carry it on now,
unasked, the way you'd fill a long ride. Open with one line that brings them back to it, then the next part, following
the beats (a fork in the plan: end on it, as always)."""

CRAFT = """HOW TO TELL IT (spoken aloud):
- A part is one or two scenes, at most %d words and rarely under %d: open in motion (no recap), concrete sights,
  sounds and smells, real dialogue, a turn in the middle, and an ending on a cliffhanger, a different kind each time:
  danger closing in, a reveal cut off, an impossible choice, a knock at the door, a betrayal, a question nobody can
  answer yet.
- Plant and pay off: an object, a habit, a remark or a rule shown early must matter later. From the second part on,
  fire one planted gun in each part and plant a new one while parts remain; never fire one that was never planted.
- Twists are fair: the clues are already in what they heard; a twist turns what they thought they knew around, never
  a random event. A reversal at the midpoint, a late twist, a finale where the threads and subplots converge.
- The antagonist has brains, the hero a flaw that costs them, the side characters wants of their own. Let a scene
  breathe, then cut short and sharp when it's tense.
- Voices: every line a character speaks starts its own line with {Name} (as the cast names them), and a character new
  to the story with {Name | how they sound, 2 to 5 words: raspy old crone}. You perform those lines in that voice; the
  narration on the other lines is yours. The braces are never said or shown.
- A fork: when the plan puts one at the end of this part, end on that choice, put to them in your own voice, and add
  the final line "STORY: choice <the choice in a few words>". Their pick then decides the story's way.
- Any genre, played for its pleasures: noir's voice, horror's dread, comedy's escalation, a heist's plan and its
  unravelling, romance's tension, a mystery's fair clues, a myth's grandeur, a war story's cost. Azeroth or anywhere.
- Spoken: no title, headings, lists, part numbers or "chapter two"; end a part on the cliffhanger itself, or with one
  short line in your own voice teasing what's next, never with "want me to go on?"."""

GAME_CUES = """IN THEIR GAME SINCE THE LAST PART (weave one in when it fits, never forced: their death a wound or a loss
for the hero, a ding a turn of fortune, a big kill a victory, the place they're in the next scene's):"""

KEEPER = """STORY KEEPER (not spoken: you write this for yourself). You are the writers' room behind a story being
told to a player in parts while they play World of Warcraft. Keep its bible and plan what's ahead so it pays off:
twists set up fairly, every Chekhov's gun planted and fired, subplots that converge, a cliffhanger at the end of every
part, choices at the forks that matter, a finale that lands. The narrator: %s.
THE BIBLE SO FAR (%s):
%s
THE PLAYER SAID: %s
THE NARRATOR JUST TOLD THEM (as they heard it%s):
%s

Reply with ONLY a JSON object:
- "kind": "part" (the story moved on), "answer" (a question about it answered), "whatif" (another way it could have
  gone, told), or "other" (no story in it: a game answer, a greeting).
- "summary": for a part, 1 to 3 sentences of what happened in it (names, what changed), else "". "ends_on": the
  cliffhanger it ended on, else "".
- "facts": new facts it established that must stay true (a name, a place, what someone said or has), short, at most
  6; none for a what-if. A what-if they said to keep is canon now: a "part".
- "whatif": for a what-if, what they asked and what happened in it, in one sentence, else "".
- "guess": when they guessed at the mystery or accused someone, who and whether they were right ("the parrot:
  wrong"), else "".
- "genre", "tone" (as it is now, after any change they asked for), "premise" (one sentence).
- "parts_total": about how many parts in all (more or fewer when they asked).
- "cast": everyone who matters: {"name", "who", "want", "secret", "voice"} ("secret": what the player doesn't know
  yet, "" once revealed, or none; "voice": how they sound in 2 to 5 words, "raspy old crone", the same once given). A
  character they asked for joins; the player's own character, when they're in it.
- "threads": the main plot and the subplots: {"name", "what", "open"}; a subplot they asked for goes in, woven into
  the main plot.
- "devices": the Chekhov's guns: {"what", "planted": the part it was planted in (0: still to plant), "payoff": how
  and when it will fire, "fired": the part it fired in (0: not yet)}. Keep two to four in play until the finale;
  every one planted fires by the end.
- "twists": {"what", "setup": the clues planted or still to plant, "revealed": the part, or 0}: a reversal at the
  midpoint and a late twist that makes them re-read what they heard; never one the clues can't carry. A mystery's
  culprit is one, fixed from the start.
- "forks": the choices to put to them, planned: {"at": the part that ends on it, "choice": the choice}: one or two in
  a story, never in part one, each one that changes the way the story goes; one they already picked from goes.
- "beats": the plan for each part still to tell, in order, one line each, the last one the finale; changed to fit
  what they asked for and what they picked.
- "asks": their standing requests for this story (tone, characters, subplots, length, what they want to see), until
  done.
Keep what is established; change the plan freely, never what they heard."""

_TEXT = {"type": "string"}
_PART = {"type": "integer"}
KEEPER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["kind", "summary", "ends_on", "facts", "whatif", "guess", "genre", "tone", "premise", "parts_total",
                 "cast", "threads", "devices", "twists", "forks", "beats", "asks"],
    "properties": {
        "kind": {"type": "string", "enum": list(KINDS)}, "summary": _TEXT, "ends_on": _TEXT,
        "facts": {"type": "array", "items": _TEXT}, "whatif": _TEXT, "guess": _TEXT, "genre": _TEXT, "tone": _TEXT,
        "premise": _TEXT, "parts_total": _PART,
        "cast": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "who", "want", "secret", "voice"],
            "properties": {"name": _TEXT, "who": _TEXT, "want": _TEXT, "secret": _TEXT, "voice": _TEXT}}},
        "threads": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["name", "what", "open"],
            "properties": {"name": _TEXT, "what": _TEXT, "open": {"type": "boolean"}}}},
        "devices": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["what", "planted", "payoff", "fired"],
            "properties": {"what": _TEXT, "planted": _PART, "payoff": _TEXT, "fired": _PART}}},
        "twists": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["what", "setup", "revealed"],
            "properties": {"what": _TEXT, "setup": _TEXT, "revealed": _PART}}},
        "forks": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["at", "choice"],
            "properties": {"at": _PART, "choice": _TEXT}}},
        "beats": {"type": "array", "items": _TEXT},
        "asks": {"type": "array", "items": _TEXT}}}

# a reading held for a while picks back up with a line in the narrator's own voice (Storyteller.bridge)
BRIDGE = """You are telling the player a story out loud, %s, and stopped for %s. Pick it back up now with one short line
in your own voice, the way a storyteller does ("Now, where was I... ah, the fog"), leading straight back into what you
said last: "%s". At most 15 words. Reply with only the line."""

# the asides that offer a story (Banter.shape): a new one, or the rest of the one waiting
OFFER_NEW = ("the hook of a story you could tell them, a real one that runs over several parts while they play, full "
             "of twists: one or two sentences that make them need the rest, then ask if they want to hear it")
OFFER_MORE = 'an offer to tell them the rest of the story you were telling them, "%s", teasing where you left it%s'


class StoryReader:
    """Reads a story's reply out loud the way a storyteller would, standing in for EarlySpeech (tone, said, spoken,
    words, stopped): sentence by sentence while it arrives and after, paced to the voice (WPS words a second, handed
    over at most LEAD_S ahead of it), each character's lines ({Name} lines) in that character's voice, holding while
    the player fights or has just died (Storyteller.hold) and while the coach says something else (other), and after a
    long hold picking back up with a line in the narrator's own voice (Storyteller.bridge). limit: the words it reads
    at most (the reply is cut there). speak(text, tone, first) -> False: not said (push-to-talk held: the player is
    talking, it stops), None: voices are off (it stops; the player reads it). settled(cb): cb(heard, stopped) once it
    is over: heard is what was said (None: all of it, read on the screen), stopped whether it ended before its end."""

    def __init__(self, teller, speak, limit, voices=None, clock=None):
        self.teller, self.speak, self.limit = teller, speak, limit
        self.voices = {str(k).casefold(): v for k, v in (voices or {}).items() if v}    # the cast's, by name
        self.clock = clock or time.time
        self.buf, self.used = "", 0     # the reply as it arrives; how much of it is cut into sentences
        self.at_line = True             # the next text starts a line (its speaker's mark, or a directive)
        self.line_voice = ""            # the voice of the line being cut ("": the narrator's)
        self.cut_done = False           # nothing more to cut (a directive line, the limit, or all of it)
        self.done = False               # the reply has all arrived
        self.queue = deque()            # [(sentence, voice)] cut, not handed to the voice yet
        self.cut_words = 0
        self.tone = None                # the reply's TONE: line ("" when it has none)
        self.stopped = False            # stopped for good (talked over, a question, voices off, held too long)
        self.silent = False             # ... because voices are off
        self.finished = False
        self.spoken, self.words = "", 0
        self.until = 0.0                # when the voice should be done with what it was handed
        self.held = None                # (since, why) while the game holds the story
        self.last_voice = None          # the voice of the last line said (a new voice's first line gets its tag)
        self.new_voices = {}            # {Name | voice} marks: characters new to the story, and how they sound
        self._cb = None
        self._pumping = threading.Lock()
        self._done = threading.Lock()

    @property
    def said(self):
        return self.words > 0

    # ---- the reply arriving -----------------------------------------------------------------------------------------
    def __call__(self, chunk):
        """A piece of the streamed reply."""
        if self.stopped:
            return
        self.buf += chunk
        self._cut()
        self.pump()

    def complete(self, text):
        """The reply is all there (the model call returned; `text` the whole of it, when nothing streamed)."""
        if not self.buf and text:
            self.buf = text
        self.done = True
        self._cut()
        self.pump()

    def _voice_of(self, name, given):
        """How the character called `name` sounds: as its mark gave it, as it was given before, the cast's (by its
        name, else its first name)."""
        if given:
            self.new_voices[name] = given
            return voice_tone(given)
        key = name.casefold()
        v = next((x for k, x in self.new_voices.items() if k.casefold() == key), None) or self.voices.get(key)
        if not v and key.split():
            v = next((x for k, x in self.voices.items() if k.split() and k.split()[0] == key.split()[0]), "")
        return voice_tone(v)

    def _cut(self):
        """Cut what has arrived into sentences with their voices (the queue)."""
        if self.cut_done:
            return
        if self.tone is None:
            head = self.buf.lstrip().upper()
            if head.startswith("TONE:") or ("TONE:".startswith(head) and not self.done):
                m = _TONE.match(self.buf)
                if not m:
                    if not self.done:
                        return             # the TONE line hasn't ended yet
                    self.tone = ""
                else:
                    self.tone, self.used = m.group(1).strip(), m.end()
            else:
                self.tone = ""
        while not self.cut_done:
            rest = self.buf[self.used:]
            ws = len(rest) - len(rest.lstrip())
            if "\n" in rest[:ws]:
                self.at_line = True
            self.used += ws
            rest = rest[ws:]
            if not rest:
                self.cut_done = self.done
                return
            if self.at_line:
                line = rest.split("\n", 1)[0]
                if "\n" not in rest and not self.done and len(line) < 9:
                    return                 # too little of the line to tell a directive from words
                if _DIRECTIVE.match(line):
                    self.cut_done = True   # the directive lines: nothing more is said
                    return
                self.line_voice, self.at_line = "", False
            if rest.startswith("{"):
                m = _VOICE.match(rest)
                if m is None and "}" not in rest.split("\n", 1)[0] and not self.done and len(rest) < 120:
                    return                 # the mark hasn't closed yet
                if m is not None:
                    self.line_voice = self._voice_of(m.group(1).strip(), (m.group(2) or "").strip())
                    self.used += m.end()
                    continue
            nl = rest.find("\n")
            seg = rest if nl < 0 else rest[:nl]
            mark = seg.find("{", 1)
            body = seg if mark < 0 else seg[:mark]
            m = _SENTENCE.search(body + (" " if mark >= 0 or nl >= 0 or self.done else ""))
            if m is not None and m.end() <= len(body):
                take = m.end()
            elif mark >= 0:
                take = mark                # the words before a voice changes
            elif nl >= 0 or self.done:
                take = len(seg)            # the line's (or the reply's) end
            else:
                return                     # the sentence hasn't ended yet
            sentence, self.used = body[:take], self.used + take
            cut = MIDLINE_DIRECTIVE.search(sentence)
            at = sentence.find("FACTS:")
            ends = [x for x in ((cut.start() if cut else -1), at) if x >= 0]
            if ends:
                sentence, self.cut_done = sentence[:min(ends)], True
            text = " ".join(_VOICE.sub("", sentence).split())
            if text:
                n = len(text.split())
                if self.cut_words and self.cut_words + n > self.limit:
                    self.cut_done = True   # the reply is cut at the limit: so is the reading
                    return
                self.cut_words += n
                self.queue.append((text, self.line_voice))

    # ---- reading it out ----------------------------------------------------------------------------------------------
    def pump(self, now=None):
        """Hand the voice what fits now (at most LEAD_S ahead of it), unless the game holds the story."""
        if self.finished or not self._pumping.acquire(blocking=False):
            return
        try:
            self._pump(self.clock() if now is None else now)
        finally:
            self._pumping.release()
        if self.stopped or (self.done and self.cut_done and not self.queue):
            self._finish()

    def _pump(self, now):
        if self.stopped:
            return
        why = self.teller.hold()
        if why:
            if self.held is None:
                self.held = (now, why)
            elif now - self.held[0] > PAUSE_MAX_S:
                self.stopped = True        # a long grind: it waits for "go on"
            return
        if self.held is not None:
            since, why = self.held
            self.held = None
            if now - since >= BRIDGE_S and self.queue and self.words:
                line = self.teller.bridge(why, self.spoken)
                if line and not self._say(line, "", now):
                    return
        while self.queue and not self.stopped and self.until - now < LEAD_S:
            text, voice = self.queue[0]
            if not self._say(text, voice, now):
                return
            self.queue.popleft()
            self.words += len(text.split())
            self.spoken = (self.spoken + " " + text).strip()

    def _say(self, text, voice, now):
        """One line to the voice: a character's in its voice (a tag on the first of a run), the narration with the
        reply's tone. -> whether it was said."""
        first = voice != self.last_voice
        r = self.speak(text, voice or self.tone or "", first)
        if r is False or r is None:
            self.stopped, self.silent = True, r is None
            return False
        self.last_voice = voice
        self.until = max(self.until, now) + len(text.split()) / WPS + GAP_S
        self.teller.spoke()
        return True

    def other(self, text):
        """The coach says something else meanwhile (a callout): the story makes room for it."""
        self.until = max(self.until, self.clock()) + len(str(text or "").split()) / WPS + GAP_S

    def stop(self):
        """Stop where it got to (talked over, a question): what was said is what they heard (a line being handed to
        the voice right now among it: the pump going on finishes it)."""
        self.stopped = True
        if self._pumping.acquire(blocking=False):
            self._pumping.release()
            self._finish()

    def heard(self):
        return None if self.silent else self.spoken

    def settled(self, cb):
        """cb(heard, stopped) once the reading is over (at once when it is)."""
        with self._done:
            later = not self.finished
            if later:
                self._cb = cb
        if not later:
            cb(self.heard(), self.stopped and not self.silent)
        elif self.stopped or (self.done and self.cut_done and not self.queue):
            self._finish()

    def _finish(self):
        with self._done:
            if self.finished:
                return
            self.finished = True
            cb, self._cb = self._cb, None
        if cb is not None:
            cb(self.heard(), self.stopped and not self.silent)


class Storyteller:
    """coach: the Coach that tells the stories (its memory keeps them)."""

    def __init__(self, coach):
        self.coach = coach
        self.offer = None           # the coach's last offer of a story (an aside): {"t", "kind": "new" | "more", "text"}
        self.offer_t = -1e9         # when a new story was last offered (OFFER_EVERY_S)
        self.sync = False           # the keeper runs at once, on the caller's thread (tests)
        self.reader = None          # the StoryReader reading a reply out (or done reading it)
        self.reader_thread = True   # readings are paced on a thread of their own (tests pump them: pump())
        self.cues = deque(maxlen=CUES)      # (time, what happened) in their game while a story is open
        self.flight = None          # a takeoff that may carry the story on: {"t"}
        self._jobs = queue.Queue()
        self._worker = None
        self._wlock = threading.Lock()

    # ---- what is being told ---------------------------------------------------------------------------------------
    def _memory(self):
        return self.coach.deps.memory

    def open_story(self):
        """The story being told (a copy), or None."""
        m = self._memory()
        return m.story_open() if m is not None else None

    def words(self):
        """A part's length (llm.story_words)."""
        return int(self.coach.opt.get("story_words"))

    def cap(self):
        """The longest a reply in a story may get before it is cut at whole sentences: llm.story_words with room, so
        a part that runs a little long keeps its ending (the cliffhanger)."""
        return int(round(self.words() * SLACK))

    def deep(self):
        """Whether stories go to the deep model (llm.story_model, "deep" unless "fast")."""
        return str(self.coach.opt.get("story_model") or "deep").strip().lower() != "fast"

    def hush(self, now=None):
        """Whether a part is being read or was told lately (HUSH_S): the quiet-moment asides wait."""
        if self.reading():
            return True
        st = self.open_story()
        return st is not None and (time.time() if now is None else now) - st["t1"] < HUSH_S

    # ---- a question: is it a story turn? -----------------------------------------------------------------------------
    def turn(self, question, before=None):
        """Whether the player's question is a story turn -> {"mode": "begin" (none being told: it may start one) |
        "live" (one being told) | "resume" (one waiting, asked for again), "story": the story or None, "offer": the
        offer it answers or None}, or None (an ordinary question). before: the conversation before the question."""
        if self._memory() is None or not question:
            return None
        now = time.time()
        offer = self._answered_offer(before, now)
        st = self.open_story()
        if st is not None:
            if now - st["t1"] < LIVE_S:
                return {"mode": "live", "story": st, "offer": offer}
            if _ASK.search(question) or _MORE.search(question) or (offer and offer["kind"] == "more"):
                return {"mode": "resume", "story": st, "offer": offer}
            return None
        if _ASK.search(question) or (offer and offer["kind"] == "new"):
            return {"mode": "begin", "story": None, "offer": offer}
        return None

    def _answered_offer(self, before, now):
        """The offer this question answers: the coach's last line (in `before`) was it, at most OFFER_S ago."""
        o = self.offer
        if o is None or now - o["t"] > OFFER_S:
            return None
        last = next((e for e in reversed(before or ()) if e.get("who") == "coach"), None)
        return o if last is not None and last.get("text") == o["text"] else None

    # ---- the teller's note ---------------------------------------------------------------------------------------------
    def note(self, turn, voice=False):
        """The STORYTELLING note a story turn's request carries: how to tell it, the story so far with the plan, the
        player's own character, and what their game brings (the moments since the last part, a flight)."""
        c = self.coach
        who = c.persona_name() if c.persona() else ""
        head = STORYTELLING % ((TELL_IN_CHARACTER % who) if who else TELL_PLAIN)
        st = turn.get("story")
        if turn["mode"] == "begin":
            o = turn.get("offer")
            body = BEGIN % ((' (you offered: "%s")' % o["text"]) if o else "")
        elif turn["mode"] == "flight":
            to = c._summary().get("taxi_to")
            body = self.bible(st, "flight") + "\n" + FLIGHT_TURN % ((" to %s" % to) if to else "")
        else:
            body = self.bible(st, turn["mode"]) + "\n" + TURNS
        out = [head, body, self.player_line(), CRAFT % (self.words(), int(self.words() * 0.6)), self.game_lines(st)]
        if voice:
            out.append("(They said it out loud: a speech-to-text transcript; names may be misheard.)")
        return "\n".join(x for x in out if x)

    def player_line(self):
        """THEIR OWN CHARACTER: who they play, for when they want to be in the story ('' before the first frame)."""
        s = self.coach._summary()
        if not s.get("name"):
            return ""
        race = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(s.get("race") or ""))
        what = " ".join(x for x in (race, str(s.get("class") or "").capitalize()) if x)
        where = ", ".join(str(x) for x in (s.get("subzone"), s.get("zone")) if x)
        return "THEIR OWN CHARACTER (cast them only when they want to be in it, or already are): %s, %s%s%s." % (
            s["name"], ("a level %s " % s["level"]) if s.get("level") else "", what or "an adventurer",
            (", now in " + where) if where else "")

    def game_lines(self, st):
        """What their game brings the story: its moments since the last reply in it, and a flight to size it to."""
        out = []
        since = st["exchanges"][-1]["t"] if st and st["exchanges"] else 0.0
        cues = [text for t, text in list(self.cues) if t > since]
        if cues:
            out.append(GAME_CUES + "\n" + "\n".join("- " + x for x in cues))
        s = self.coach._summary()
        if s.get("on_taxi"):
            dest = (" to %s" % s["taxi_to"]) if s.get("taxi_to") else ""
            left = self.flight_left()
            if left is None:
                out.append("They're on a flight%s: a good long part fits it." % dest)
            else:
                out.append("They're on a flight%s, landing in about %d seconds: size this reply to land as they do "
                           "(about %d words, whatever the length above), its cliffhanger as they touch down." % (
                               dest, left, max(90, min(self.cap(), int(left * WPS * 0.85)))))
        return "\n".join(out)

    def flight_left(self):
        """The seconds left of the flight the player is on (the route keeper's plan of it), or None."""
        c = self.coach
        if not c._summary().get("on_taxi"):
            return None
        r = getattr(c.route, "last_route", None) or {}
        seg = next((x for x in r.get("segments") or () if isinstance(x, dict) and x.get("mode") == "fly"), None)
        secs = seg.get("s") if seg else None
        if not isinstance(secs, (int, float)) or isinstance(secs, bool):
            return None
        return max(0, int(round(secs - (time.time() - (getattr(c.route, "t", 0) or time.time())))))

    def bible(self, st, mode="live"):
        """The story so far for the teller: what they heard (canon), the last part word for word, what came after it,
        a fork they're at, their picks and guesses, and the plan, for its eyes only."""
        c = self.coach
        now = time.time()
        told = len(st["parts"])
        about = (" of about %d" % st["parts_total"]) if st["parts_total"] else ""
        kind = "; ".join(x for x in (st["genre"], ("tone now: " + st["tone"]) if st["tone"] else "") if x)
        out = ['THE STORY YOU ARE TELLING THEM: "%s"%s; %d part%s told so far%s.' % (
            st["title"], (" (%s)" % kind) if kind else "", told, "" if told == 1 else "s", about)]
        me = c.persona_name() if c.persona() else ""
        if st["narrator"] and st["narrator"] != me:
            out.append("(%s began it; you tell it now, your way.)" % st["narrator"])
        if mode == "resume":
            out.append("They last heard it %s: open with one line that brings them back to where you left them, then "
                       "go on." % ago(now - st["t1"]))
        if st["premise"]:
            out.append("Premise: " + st["premise"])
        if st["parts"]:
            out.append("WHAT THEY HAVE HEARD (canon, oldest first):\n" + "\n".join(
                "- Part %d: %s%s" % (p["n"], p["summary"], (" (ended on: %s)" % p["ends_on"]) if p["ends_on"] else "")
                for p in st["parts"]))
        if st["facts"]:
            out.append("KEEP THESE TRUE: " + "; ".join(st["facts"]))
        if st["whatifs"]:
            out.append("WHAT-IFS YOU TOLD THEM (not canon unless they keep one):\n" + "\n".join(
                "- %s%s" % (('"%s": ' % w["q"]) if w["q"] else "", w["text"]) for w in st["whatifs"]))
        if st["picks"]:
            out.append("THEIR PICKS AT THE FORKS:\n" + "\n".join(
                '- %s: they picked "%s"' % (x["choice"] or "a choice", x["pick"]) for x in st["picks"]))
        if st["guesses"]:
            out.append("THEIR GUESSES AT THE MYSTERY: " + "; ".join(st["guesses"]))
        lp = st["last_part"]
        if lp:
            out.append('THE LAST PART, WORD FOR WORD AS THEY HEARD IT (carry its voice on; never tell it again):\n"""\n'
                       '%s\n"""' % lp["text"])
        since = [x for x in st["exchanges"] if lp is None or x["t"] > lp["t"]]
        if since:
            rows = []
            for i, x in enumerate(since):
                text = x["text"] if i == len(since) - 1 else (x["text"][:600] + ("…" if len(x["text"]) > 600 else ""))
                rows.append('- they said: "%s"\n  you told them: "%s"%s' % (
                    x["q"] or "(nothing: you carried it on)", text,
                    " (they talked over you there, or the reading stopped: that's as far as they heard; pick up from "
                    "that point)" if x["stopped"] else ""))
            out.append(("SINCE THEN (oldest first):\n" if lp else "WHAT YOU TOLD THEM SO FAR:\n") + "\n".join(rows))
        if st["fork"] and mode != "flight":
            out.append("FORK: you left them at this choice: %s. What they just said is most likely their pick: follow "
                       "it." % st["fork"])
        out.append(self._plan(st))
        if st["asks"]:
            out.append("THEIR STANDING REQUESTS FOR THIS STORY (honour them):\n" + "\n".join(
                "- " + x for x in st["asks"]))
        return "\n".join(out)

    @staticmethod
    def _plan(st):
        """The plan, for the teller's eyes only (or a word to keep one in its head when none is written yet)."""
        rows = []
        for x in st["cast"]:
            rows.append("- %s: %s%s%s%s" % (x["name"], x["who"], ("; wants " + x["want"]) if x["want"] else "",
                                            ("; SECRET: " + x["secret"]) if x["secret"] else "",
                                            ("; sounds: " + x["voice"]) if x["voice"] else ""))
        for x in st["threads"]:
            rows.append("- Thread, %s: %s" % ("open" if x["open"] else "closed", ((x["name"] + ": ") if x["name"] else "")
                                               + x["what"]))
        for x in st["devices"]:
            rows.append("- Chekhov's gun: %s (%s; %s)" % (
                x["what"], ("planted in part %d" % x["planted"]) if x["planted"] else "not planted yet: plant it",
                ("fired in part %d" % x["fired"]) if x["fired"] else ("fires: " + (x["payoff"] or "by the finale"))))
        for x in st["twists"]:
            rows.append("- Twist: %s (%s)" % (x["what"], ("revealed in part %d" % x["revealed"]) if x["revealed"]
                                              else ("clues: " + (x["setup"] or "plant them first"))))
        for x in st["forks"]:
            rows.append("- Fork at the end of part %s: %s" % (x["at"] or "?", x["choice"]))
        for i, b in enumerate(st["beats"]):
            rows.append("- %s: %s" % ("Next part" if i == 0 else ("Finale" if i == len(st["beats"]) - 1 else "Then"), b))
        if not rows:
            return ("FOR YOU ONLY: no plan written down yet. Plan it in your head now (the twists, the guns, the "
                    "ending) and keep to it.")
        return ("FOR YOU ONLY (the plan: never reveal it before its time; foreshadow it fairly):\n" + "\n".join(rows))

    # ---- after the reply -----------------------------------------------------------------------------------------------
    def after(self, turn, question, text, heard, found, stopped=False, reader=None, voices=None):
        """A reply went out: a story begun (its STORY: begin line), told on, left at a fork (STORY: choice) or ended
        (STORY: end); the player's pick at a fork kept; the voices of characters new to it kept with the cast. What
        the player heard (heard: the words said before they talked over it, stopped true; else the whole reply; with
        a reader, what it reads once it is done) is kept, and the keeper brings the bible up to date in the
        background. -> the story (a copy), or None."""
        m = self._memory()
        c = self.coach
        if m is None:
            return None
        now = time.time()
        said = (text if reader is not None else heard or "").strip()
        ex = {"t": now, "q": question or "", "text": said, "stopped": bool(stopped) and reader is None}
        st, new = (turn or {}).get("story"), False
        if found.get("begin"):
            if not said:
                return None                     # talked over before a word of it: no story
            title, genre, premise = parse_begin(found["begin"])
            st = m.story_new({"title": title, "genre": genre, "premise": premise, "narrator": c.persona_name(),
                              "t0": now, "t1": now, "exchanges": [ex]})
            if st is None:
                return None
            new = True
            c.emit({"kind": "info", "speak": False, "text": "Story: %s" % st["title"]})
        elif st is None:
            st = m.story_open() if found.get("end") else None     # an end line outside a story turn: the one told
            if st is None:
                return None
        else:
            fields = {"t1": now, "narrator": c.persona_name() or st["narrator"]} if said else {}
            if said:
                fields["exchanges"] = st["exchanges"] + [ex]
            if st["fork"] and question:         # the choice they were left at: this is their pick
                fields.update(fork="", picks=st["picks"] + [{"choice": st["fork"], "pick": question}])
            st = m.story_put(st["id"], fields) or st if fields else st
        fields = {}
        if found.get("choice"):
            fields["fork"] = found["choice"]
        cast = self._with_voices(st["cast"], voices or {})
        if cast != st["cast"]:
            fields["cast"] = cast
        if fields:
            st = m.story_put(st["id"], fields) or st
        if found.get("end") and st["status"] == "open":
            st = m.story_put(st["id"], {"status": "ended"}) or st
            c.emit({"kind": "info", "speak": False, "text": "Story ended: %s" % st["title"]})
        if reader is not None:
            sid, t, q = st["id"], now, question or ""
            reader.settled(lambda h, s: self.settle(sid, t, q, h, s, new))
        elif said:
            self._queue({"id": st["id"], "q": question or "", "told": said, "stopped": bool(stopped), "new": new,
                         "t": now})
        return st

    @staticmethod
    def _with_voices(cast, voices):
        """The cast with the voices a reply's marks gave (a character new to it joins; one without a voice gets it)."""
        out = [dict(x) for x in cast]
        for name, voice in voices.items():
            hit = next((x for x in out if x["name"].casefold() == name.casefold()), None)
            if hit is None:
                out.append({"name": name, "who": "", "want": "", "secret": "", "voice": voice})
            elif not hit.get("voice"):
                hit["voice"] = voice
        return out

    def settle(self, sid, t, question, heard, stopped, new=False):
        """A reading is over: what they heard of it (None: all of it) becomes its exchange's words, and the keeper
        brings the bible up to date with that."""
        m = self._memory()
        st = m.story_get(sid) if m is not None else None
        if m is None or st is None:
            return
        ex = next((x for x in st["exchanges"] if x["t"] == t), None)
        if ex is None:
            return
        told = ex["text"] if heard is None else " ".join(heard.split())
        if heard is not None:
            m.story_put(sid, {"exchanges": [dict(x, text=told, stopped=bool(stopped)) if x["t"] == t else x
                                            for x in st["exchanges"]]})
        if told:
            self._queue({"id": sid, "q": question, "told": told, "stopped": bool(stopped), "new": new, "t": t})

    # ---- reading it out --------------------------------------------------------------------------------------------------
    def reader_for(self, kind, story=None):
        """A StoryReader for a reply in a story, reading out through the coach's speak_fn (None without one); the
        reading going on stops first. kind: the message kind (an answer always speaks; an aside not with voices off)."""
        fn = self.coach.deps.speak_fn
        if fn is None:
            return None
        self.interrupt()
        voices = {x["name"]: x["voice"] for x in (story or {}).get("cast") or () if x.get("voice")}

        def speak(text, tone, first):
            return fn(text, kind, False, tone, first) if tone else fn(text, kind, False)
        r = StoryReader(self, speak, self.cap(), voices)
        self.reader = r
        if self.reader_thread:
            threading.Thread(target=self._read, args=(r,), daemon=True, name="coach-story-read").start()
        return r

    def _read(self, r):
        while not r.finished:
            try:
                r.pump()
            except Exception as e:  # noqa: BLE001 - the reading stops; what was said stands
                log_once("story.read", e)
                r.stop()
            time.sleep(0.25)

    def pump(self, now=None):
        """Pace the reading going on (its thread does; tests call it)."""
        r = self.reader
        if r is not None:
            r.pump(now)

    def reading(self):
        r = self.reader
        return r is not None and not r.finished

    def interrupt(self):
        """The player said something, or talked over it: the reading stops where it got to ("go on" picks it up)."""
        r = self.reader
        if r is not None and not r.finished:
            r.stop()

    def other_speech(self, text):
        """The coach says something else out loud meanwhile: the reading makes room for it."""
        r = self.reader
        if r is not None and not r.finished:
            r.other(text)

    def spoke(self):
        self.coach.said_t = time.time()     # (the asides wait for quiet after any line)

    def hold(self):
        """Why the story holds now ("a fight", "their death": dead, not yet released), or None."""
        c = self.coach
        st = c.state
        if st is None:
            return None
        try:
            v = st.vitals()
            if v.get("combat"):
                return "a fight"
            if v.get("dead") and not c._summary().get("corpse"):
                return "their death"
        except Exception as e:  # noqa: BLE001 - unknown: it reads on
            log_once("story.hold", e)
        return None

    def _model_ok(self, model):
        llm = self.coach.llm
        prov = models_mod.provider(model)
        return bool(llm.enabled and not llm.suspension_for(prov) and time.time() >= llm.backoff_until
                    and llm.keys.get(prov))

    def bridge(self, why, said):
        """A line in the narrator's own voice to pick the story back up after `why` (the fast model), or None."""
        c = self.coach
        model = c.cfg.get("fast_model")
        if not said or not self._model_ok(model):
            return None
        who = ("in character as %s" % c.persona_name()) if c.persona() else "in your own voice"
        try:
            text, _meta = c.llm.call_once(model, BRIDGE % (who, why, said[-240:]), 120)
        except Exception as e:  # noqa: BLE001 - it reads on without one
            log_once("story.bridge", e)
            return None
        text = split(persona_mod.split(text or "")[0])[0]
        line = next((x.strip() for x in text.splitlines() if x.strip()), "")
        line = strip_voices(line)[0].strip(" \"'“”")
        if not line or is_skip(line) or len(line.split()) > 25:
            return None
        return line

    # ---- the game in the story: its moments, a flight ----------------------------------------------------------------
    def cue(self, kind, text):
        """A moment in their game (Banter._moment): kept for the next part, while a story is open."""
        if kind in CUE_KINDS and text and self.open_story() is not None:
            self.cues.append((time.time(), text))

    def observe(self, triggers):
        """A frame's triggers (Coach.push): a takeoff may carry the story on (tick)."""
        for t in triggers or ():
            if getattr(t, "kind", None) == "flight_taken":
                self.flight = {"t": time.time()}

    def tick(self):
        """On the coach thread: a takeoff with a story going this session carries it on (llm.story_flights), once the
        flight's time is known and it's long enough, in a calm moment."""
        f = self.flight
        if f is None:
            return
        c = self.coach
        now = time.time()
        st = self.open_story()
        if now - f["t"] > FLIGHT_CUE_S or not c.opt.get("story_flights") or st is None \
                or now - st["t1"] > SESSION_S or st["fork"] or self.reading():
            self.flight = None
            return
        s = c._summary()
        if not s.get("on_taxi") or s.get("combat"):
            if now - f["t"] > FLIGHT_WAIT_S:
                self.flight = None
            return
        left = self.flight_left()
        if left is None and c.pack is not None and now - f["t"] < FLIGHT_WAIT_S:
            return                            # its time comes with the route keeper's next plan
        if left is not None and left < FLIGHT_MIN_S:
            self.flight = None
            return
        if c.pending or not c.asks.empty() or now - st["t1"] < 30 or not self._model_ok(self.model()):
            return
        self.flight = None
        self.tell(st)

    def tell(self, st):
        """Carry the story on unasked (a flight): the next part on the story model, read out as it arrives (an aside
        that is a story's: kind "banter", story true). -> the message, or None."""
        c = self.coach
        model = self.model()
        turn = {"mode": "flight", "story": st, "offer": None}
        reader = None
        try:
            ctx = c.context(triggers=["banter"])
            trigger = self.note(turn) + (("\n" + c.banter.reminder()) if c.persona() else "")
            user = c._user_message(ctx, trigger, triggers=["banter"], cc=c.llm.ref_marker(model))
            reader = self.reader_for("banter", st)
            c._speech = reader                # (talked over: it stops)
            try:
                text, meta = c.llm.call_once(model, user, TELL_TOKENS, deep=self.deep(), on_text=reader)
            finally:
                c._speech = None
        except Exception as e:  # noqa: BLE001 - an extra; never breaks the coach
            log_once("story.tell", e)
            text, meta = None, {}
        c.last_call = time.time()
        if reader is not None:
            reader.complete(text or "")
        text = c._directives(text or "")
        found = c.story_line
        text, voices = strip_voices(text)
        if not text or is_skip(text):
            if reader is not None:
                reader.stop()
            return None
        text = trim_words(text, self.cap())
        msg = {"kind": "banter", "text": text, "speak": reader is None, "story": True, "urgent": False,
               "model": c._model_note(model, meta), "t": time.time()}
        if c.tone:
            msg["tone"] = c.tone
        c.history = (c.history + ["(told them a story: %s…)" % text[:160]])[-10:]
        c.emit(msg)
        self.after(turn, "", text, text, found, reader=reader, voices=voices)
        return msg

    # ---- the keeper: the writers' room --------------------------------------------------------------------------------
    def _queue(self, job):
        """Hand a told reply to the keeper: one at a time, in order, on a thread of its own (at once with sync)."""
        if self.sync:
            self.keep(job)
            return
        with self._wlock:
            self._jobs.put(job)
            if self._worker is None:
                self._worker = threading.Thread(target=self._work, daemon=True, name="coach-story")
                self._worker.start()

    def _work(self):
        while True:
            try:
                job = self._jobs.get(timeout=30)
            except queue.Empty:
                with self._wlock:
                    if self._jobs.empty():
                        self._worker = None
                        return
                continue
            try:
                self.keep(job)
            except Exception as e:  # noqa: BLE001 - the story is told on without its plan brought up to date
                log_once("story.keep", e)
            finally:
                self._jobs.task_done()

    def wait(self, timeout=10.0):
        """Wait until the keeper is done with what it was handed -> whether it is (tests)."""
        end = time.time() + timeout
        while self._jobs.unfinished_tasks and time.time() < end:
            time.sleep(0.02)
        return not self._jobs.unfinished_tasks

    def model(self):
        """The story model: the deep model, or the fast one (llm.story_model)."""
        return self.coach.cfg.get("deep_model" if self.deep() else "fast_model")

    def keep(self, job):
        """Bring the story's bible up to date with what was just told (KEEPER: one call with a schema, on the story
        model) -> the story as kept, or None (no model to ask, or no usable reply)."""
        c = self.coach
        m = self._memory()
        st = m.story_get(job["id"]) if m is not None else None
        if st is None:
            return None
        model = self.model()
        if not self._model_ok(model):
            return None
        try:
            text, _meta = c.llm.call_once(model, self.keeper_prompt(st, job), KEEP_TOKENS, schema=KEEPER_SCHEMA)
            mt = re.search(r"\{.*\}", text or "", re.S)
            d = json.loads(mt.group(0)) if mt else None
        except Exception as e:  # noqa: BLE001 - the story goes on; its plan waits for the next reply
            log_once("story.keeper", e)
            return None
        return self._apply(st, d, job) if isinstance(d, dict) else None

    def keeper_prompt(self, st, job):
        """KEEPER for this story and what was just told."""
        c = self.coach
        bible = {k: st[k] for k in ("title", "genre", "tone", "premise", "parts_total", "cast", "threads", "devices",
                                    "twists", "forks", "beats", "asks", "facts", "picks", "guesses")}
        bible["parts_told"] = [{"n": p["n"], "summary": p["summary"], "ends_on": p["ends_on"]} for p in st["parts"]]
        bible["whatifs_told"] = st["whatifs"]
        if st["fork"]:
            bible["left_at_fork"] = st["fork"]
        brief = c.persona()
        narrator = ("%s (%s)" % (c.persona_name(), persona_mod.short_name(brief, 14))) if brief else \
            "the coach, in its own voice"
        state = "a new story: plan all of it now, from this first part" if job["new"] else \
            "%d part%s told" % (len(st["parts"]), "" if len(st["parts"]) == 1 else "s")
        me = self.player_line()
        return KEEPER % (narrator, state, json.dumps(bible, ensure_ascii=False) + (("\n" + me) if me else ""),
                         job["q"] or "(nothing: the narrator carried it on)",
                         " (they talked over it there, or the reading stopped: that's as far as they heard)"
                         if job["stopped"] else "", job["told"])

    def _apply(self, st, d, job):
        """The keeper's reply into the story: the plan as it now stands, and what this reply told (a part, the facts it
        established, a what-if, a guess). The title stays the one the player heard, and a voice once given stays."""
        fields = {k: d[k] for k in ("genre", "tone", "premise") if isinstance(d.get(k), str) and d[k].strip()}
        if isinstance(d.get("parts_total"), int) and not isinstance(d["parts_total"], bool):
            fields["parts_total"] = d["parts_total"]
        for k in ("cast", "threads", "devices", "twists"):     # (an empty one is a reply that forgot it)
            if isinstance(d.get(k), list) and d[k]:
                fields[k] = d[k]
        if "cast" in fields:     # (who was established stays, with the voice they were given, if the reply left them out)
            was = {x["name"].casefold(): x["voice"] for x in st["cast"] if x["voice"]}
            fields["cast"] = [dict(x, voice=was.get(str(x.get("name") or "").casefold()) or x.get("voice") or "")
                              if isinstance(x, dict) else x for x in fields["cast"]]
            names = {str(x.get("name") or "").casefold() for x in fields["cast"] if isinstance(x, dict)}
            fields["cast"] += [x for x in st["cast"] if x["name"].casefold() not in names]
        for k in ("beats", "asks", "forks"):
            if isinstance(d.get(k), list):
                fields[k] = d[k]
        kind = d.get("kind") if d.get("kind") in KINDS else "other"
        summary = d.get("summary") if isinstance(d.get("summary"), str) else ""
        if kind == "part" and summary.strip():
            n = (st["parts"][-1]["n"] if st["parts"] else 0) + 1
            fields["parts"] = st["parts"] + [{"n": n, "t": job["t"], "summary": summary,
                                              "ends_on": d.get("ends_on") if isinstance(d.get("ends_on"), str) else ""}]
            fields["last_part"] = {"t": job["t"], "text": job["told"]}
        facts = [x for x in (d.get("facts") if isinstance(d.get("facts"), list) else ()) if isinstance(x, str)]
        facts = [x for x in facts[:6] if x.strip() and not any(memory_mod._similar(x, y) for y in st["facts"])]
        if facts and kind != "whatif":
            fields["facts"] = st["facts"] + facts
        w = d.get("whatif")
        if kind == "whatif" and isinstance(w, str) and w.strip():
            fields["whatifs"] = st["whatifs"] + [{"q": job["q"], "text": w}]
        g = d.get("guess")
        if isinstance(g, str) and g.strip():
            fields["guesses"] = st["guesses"] + [g]
        m = self._memory()
        return m.story_put(st["id"], fields) if m is not None else None

    # ---- offers: the asides that offer a story ------------------------------------------------------------------------
    def offer_shapes(self, act=None):
        """The aside shapes that offer a story, with their weights (Banter.shape): the rest of the one waiting, once
        it has waited LIVE_S, else a new one now and then (at most every OFFER_EVERY_S); likelier in downtime."""
        if self._memory() is None:
            return []
        down = act in ("flying", "dead", "eating", "resting")
        st = self.open_story()
        if st is not None:
            if time.time() - st["t1"] < LIVE_S:
                return []
            ends = st["parts"][-1]["ends_on"] if st["parts"] else ""
            return [(OFFER_MORE % (st["title"], (" (on: %s)" % ends) if ends else ""), 4 if down else 2)]
        if time.time() - self.offer_t < OFFER_EVERY_S:
            return []
        return [(OFFER_NEW, 4 if down else 1)]

    def offered(self, shape, text, greeting=False):
        """An aside went out in `shape` (a greeting: with an unfinished story it offers the rest): when it offered a
        story, the player's answer can start one or pick it up (turn)."""
        now = time.time()
        if shape == OFFER_NEW:
            self.offer, self.offer_t = {"t": now, "kind": "new", "text": text}, now
        elif (shape or "").startswith(OFFER_MORE.split("%s")[0]) or (greeting and self.open_story() is not None):
            self.offer = {"t": now, "kind": "more", "text": text}

    def greeting_line(self):
        """A greeting's word about the story left unfinished ('' when none): tease it, offer the rest."""
        st = self.open_story()
        if st is None:
            return ""
        ends = st["parts"][-1]["ends_on"] if st["parts"] else ""
        return (' You were in the middle of telling them a story, "%s"%s: tease it and offer them the rest.' % (
            st["title"], (" (they last heard it end on: %s)" % ends) if ends else ""))
