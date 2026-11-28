#!/usr/bin/env python3
"""Stories (storyteller.py): the coach tells a story as a serial in parts, in character, on the story model; the
player steers it (go on, a question, a what-if, a change, their pick at a fork, a guess, a new one, enough) and a
keeper keeps its bible and plan in the background, so twists and Chekhov's guns pay off across parts. A part is read
out paced like a storyteller's reading (StoryReader): each character in its voice, holding through a fight, picking
back up after; a flight carries the story on, sized to land with it; the game's moments go into the next part. A
local fake model server answers: no paid API.

Run: python3 tests/test_stories.py   (prints OK)
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import time

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "companion"))
from coach_deps import CoachDeps  # noqa: E402
from glidedb import GlideDB  # noqa: E402
from replies import EarlySpeech  # noqa: E402
from rules import Trigger  # noqa: E402
from state import GameState  # noqa: E402
import coach  # noqa: E402
import memory as memory_mod  # noqa: E402
import storyteller  # noqa: E402


def check(cond, what):
    if not cond:
        raise SystemExit("FAIL: " + what)


def sse(events):
    out = []
    for e in events:
        out += [b"event: " + e["type"].encode() + b"\n", b"data: " + json.dumps(e).encode() + b"\n", b"\n"]
    return out


class A(http.server.BaseHTTPRequestHandler):
    bodies, replies = [], []

    def log_message(self, *a):
        pass

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        A.bodies.append(b)
        text = A.replies.pop(0)
        if b.get("stream"):                 # a spoken reply streams in pieces (early speech)
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            ev = [{"type": "message_start", "message": {"content": [], "usage": {"input_tokens": 10}}},
                  {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}}]
            ev += [{"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text[i:i + 40]}}
                   for i in range(0, len(text), 40)]
            ev += [{"type": "content_block_stop", "index": 0},
                   {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 30}}]
            for line in sse(ev):
                self.wfile.write(line)
            return
        out = {"content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
               "usage": {"input_tokens": 10, "output_tokens": 3}}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def user_text(b):
    m = b["messages"][-1]["content"]
    return m if isinstance(m, str) else "".join(x.get("text", "") for x in m if x.get("type") == "text")


CAST = [{"name": "Wick", "who": "a smuggler's boy", "want": "to buy his sister back", "secret": "",
         "voice": "trembling young boy"},
        {"name": "Mother Gull", "who": "the harbour witch", "want": "the lantern",
         "secret": "she drowned the boy's father herself", "voice": "raspy old crone"}]


def keeper(**kw):
    """A keeper reply: the whole plan, with what this reply told."""
    d = {"kind": "part", "summary": "", "ends_on": "", "facts": [], "whatif": "", "guess": "",
         "genre": "pirate ghost story", "tone": "eerie, salty",
         "premise": "A smuggler's boy steals a lantern that shows the drowned.", "parts_total": 6, "cast": CAST,
         "threads": [{"name": "the lantern", "what": "who wants it and why", "open": True}],
         "devices": [{"what": "the cracked brass key on Wick's neck", "planted": 1,
                      "payoff": "opens the sea-chest in the finale", "fired": 0}],
         "twists": [{"what": "the ghost guiding Wick is his father", "setup": "the humming of the old shanty",
                     "revealed": 0}],
         "forks": [], "beats": ["Wick is hunted along the docks", "the shanty in the fog", "the finale at the wreck"],
         "asks": []}
    d.update(kw)
    return json.dumps(d)


STORY_1 = " ".join(
    "Sentence %d of the first part, where the fog rolls in over Booty Bay and the boy Wick climbs the rigging." % i
    for i in range(1, 14)) + " And then the lantern lit itself."
STORY_2 = ("The docks were empty. Wick ran. Behind him, the shanty started up again, out of the fog, in a voice he "
           "knew. He didn't dare turn round. The key at his neck burned cold.")

srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), A)
threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True).start()
os.environ["ANTHROPIC_API_KEY"] = "test"
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "coach_memory.json")
mem = memory_mod.Memory(path)
said, spoken, tones, barge_after = [], [], [], [None]
c = None


def speak(t, kind, urgent, *rest):
    spoken.append(t)
    tones.append((t, rest[0] if rest else "", rest[1] if len(rest) > 1 else True))
    if barge_after[0] is not None and len(spoken) >= barge_after[0]:
        barge_after[0] = None
        c.barge()                            # the player holds push-to-talk mid-part
    return True


c = coach.Coach({"api_url": "http://127.0.0.1:%d/v1/messages" % srv.server_address[1],
                 "fast_model": "claude-haiku-4-5-20251001", "deep_model": "claude-sonnet-5-5",
                 "persona": "A grizzled dwarf drill sergeant from Ironforge. Calls you recruit.",
                 "persona_name": "Sarge"},
                GlideDB("/x.db"), lambda m: said.append(m), offline_ok=True,
                deps=CoachDeps(memory=mem, speak_fn=speak))
mem.character_save("Sarge", c.persona())
st_ = c.stories
st_.sync = True                             # the keeper runs at once, in order (its reply follows the teller's)
st_.reader_thread = False                   # the readings are paced by read_all() on a clock run fast
CORE = {"t": "1000", "l": "7", "x": "2000", "X": "4500", "cl": "WARRIOR", "mp": "1426", "px": "4650", "py": "5300"}
gs = GameState()
gs.update(dict(CORE), {"pg": "B", "cl": "WARRIOR", "ra": "Dwarf", "fa": "Alliance", "nm": "T"})
c.push([], gs)


def frame(**core):
    gs.update(dict(CORE, **core), {})
    c.push([], gs)


def infos():
    return [m["text"] for m in said if m.get("kind") == "info"]


def read_all():
    """Read the reading going on to its end, the clock run fast (the voice takes its time)."""
    t = time.time()
    for _ in range(400):
        if not st_.reading():
            return
        t += 20
        st_.pump(t)
    raise SystemExit("FAIL: the reading never ended")


def ask(q, *replies, voice=False):
    """A story turn: the teller's reply, read out to its end, then the keeper's. -> (answer, teller body, keeper
    body or None)."""
    A.replies.extend(replies)
    n0 = len(A.bodies)
    r = c.answer_once(q, voice=voice)
    read_all()
    return r["answer"], A.bodies[n0], (A.bodies[n0 + 1] if len(A.bodies) > n0 + 1 else None)


# ---- the STORY lines: split off, never spoken; the begin line's parts; the voice marks ---------------------------
text, found = storyteller.split("Arr, so it began. STORY: begin The Lantern | gothic | A boy finds a lamp.\nFACTS: none")
check(text == "Arr, so it began.\nFACTS: none" and found["begin"] == "The Lantern | gothic | A boy finds a lamp."
      and not found["end"], "a mid-line STORY line is split off: %r %r" % (text, found))
check(storyteller.split("The end of it.\nSTORY: end")[1]["end"], "STORY: end")
check(storyteller.split("Left or right?\nSTORY: choice the crypt or the ship")[1]["choice"] == "the crypt or the ship",
      "STORY: choice")
check(storyteller.split("Story: it's about the Defias.")[1] == {"begin": None, "choice": None, "end": False},
      "an answer's own 'Story:' line is the answer's")
check(storyteller.parse_begin("The Lantern | gothic mystery | A boy finds a lamp.") ==
      ("The Lantern", "gothic mystery", "A boy finds a lamp"), "title, genre, premise")
check(storyteller.parse_begin("The Lantern: A boy finds a lamp") == ("The Lantern", "", "A boy finds a lamp"),
      "title and premise")
got = []
sp = EarlySpeech(lambda t, u: got.append(t), 400)
sp("It began in the fog. The boy ran.\nSTORY: begin The Lantern | gothic | A boy.\n")
check(got == ["It began in the fog.", "The boy ran."] and sp.stopped, "early speech stops at the STORY line: %r" % got)
check(storyteller.strip_voices('{Mother Gull | raspy old crone} "Give it here."\nThe fog. {Wick}: "Never!"') ==
      ('"Give it here."\nThe fog. "Never!"', {"Mother Gull": "raspy old crone"}), "voice marks are never shown")
check(storyteller.voice_tone("Raspy, cackling old crone (very old!) 3x") == "raspy cackling old crone very old",
      "a voice as a tone: ElevenLabs v3's tag form")


# ---- the reading: paced, in voices, held through a fight, picked back up -----------------------------------------
class Teller:
    why, bridged = None, []

    def hold(self):
        return self.why

    def bridge(self, why, said_so_far):
        self.bridged.append((why, said_so_far))
        return "Now, where was I?"

    def spoke(self):
        pass


T, out, done = [1000.0], [], []
teller = Teller()
r = storyteller.StoryReader(teller, lambda t, tone, first: out.append((t, tone, first)) or True, 400,
                            {"Wick": "trembling young boy"}, clock=lambda: T[0])
r.settled(lambda h, s: done.append((h, s)))
r("TONE: low, gravelly\nThe fog rolled in over the bay, thick as porridge.\n{Mother Gull | raspy old crone} \"Give ")
r("me the lantern, boy.\" She held out a claw.\n{Wick} \"Never!\"\nHe ran.\nSTORY: choice the crypt or the ship\n")
r.complete("")
check(out == [("The fog rolled in over the bay, thick as porridge.", "low, gravelly", True),
              ('"Give me the lantern, boy."', "raspy old crone", True)],
      "only what the voice can say in the next few seconds, each line in its voice: %r" % out)
T[0] += 3
r.pump()
check(out[2] == ("She held out a claw.", "raspy old crone", False), "her line goes on in her voice: %r" % out)
teller.why = "a fight"
T[0] += 20
r.pump()
check(len(out) == 3 and not done, "a fight: the story holds")
teller.why = None
T[0] += 10
r.pump()
T[0] += 30
r.pump()
check(teller.bridged and teller.bridged[0][0] == "a fight" and out[3] == ("Now, where was I?", "low, gravelly", True),
      "picked back up with a line in the narrator's voice: %r" % out[3:])
check(out[4] == ('"Never!"', "trembling young boy", True) and out[5] == ("He ran.", "low, gravelly", True),
      "the cast's voice for Wick, the narrator after: %r" % out[4:])
check(done == [('The fog rolled in over the bay, thick as porridge. "Give me the lantern, boy." She held out a claw. '
                '"Never!" He ran.', False)] and not any("STORY" in x[0] or "{" in x[0] for x in out),
      "read to its end, never a mark or a STORY line: %r" % done)
check(r.new_voices == {"Mother Gull": "raspy old crone"}, "a mark's voice is kept for the cast")
# the coach says something else: the story makes room
r2 = storyteller.StoryReader(teller, lambda t, tone, first: out.append((t, tone, first)) or True, 400, clock=lambda: T[0])
r2.other("Turn in Supplies to Tannok, 20 yards east, then grab the flight master and head straight for Ironforge.")
r2.complete("One short line. Another.")
check(not r2.said, "a callout being said: the story waits its turn")
# talked over (push-to-talk held), voices off, the length cut
calls = []
r3 = storyteller.StoryReader(teller, lambda t, tone, first: calls.append(t) or len(calls) < 2, 400, clock=lambda: T[0])
r3.settled(lambda h, s: done.append((h, s)))
r3.complete("First line here. Second line here.")
check(r3.stopped and done[-1] == ("First line here.", True), "talked over: what was said is what they heard")
r4 = storyteller.StoryReader(teller, lambda t, tone, first: None, 400, clock=lambda: T[0])
r4.settled(lambda h, s: done.append((h, s)))
r4.complete("Voices are off here.")
check(done[-1] == (None, False), "voices off: they read all of it")
r5 = storyteller.StoryReader(teller, lambda t, tone, first: True, 8, clock=lambda: T[0])
r5.complete("One two three four five. Six seven eight nine ten. Eleven.")
check(r5.cut_words == 5 and r5.spoken == "One two three four five." and r5.finished, "cut at the length limit")

# ---- an ordinary question is no story turn -----------------------------------------------------------------------
A.replies.append("TONE: gruff\nNorth to the mine, recruit.\nFACTS: none")
c.answer_once("where do I go next?")
check("STORYTELLING" not in user_text(A.bodies[-1]) and mem.story_open() is None, "an ordinary question")

# ---- asked for a story: part one, in character, on the deep model, long, read out; the story begins ---------------
spoken.clear()
ans, teller_b, kept = ask("Sarge, tell me a pirate story with some proper twists",
                          "TONE: low, conspiratorial\n" + STORY_1 +
                          "\nSTORY: begin The Drowned Lantern | pirate ghost story | A smuggler's boy steals a lantern "
                          "that shows the drowned.\nFACTS: none",
                          keeper(summary="Wick steals a lantern from a wreck off Booty Bay; it lights itself.",
                                 ends_on="the lantern lit itself", facts=["Wick wears a cracked brass key"]))
u = user_text(teller_b)
check("STORYTELLING" in u and "THEY MAY WANT A STORY" in u and "as Sarge" in u, "the begin note, in character")
check("Chekhov" in u and "cliffhanger" in u and "{Name | how they sound" in u and "A mystery" in u,
      "the craft: guns, cliffhangers, voices, mysteries")
check("THEIR OWN CHARACTER (cast them only when they want to be in it, or already are): T, a level 7 Dwarf Warrior"
      in u, "their own character, for when they want to be in it")
check(teller_b["model"] == "claude-sonnet-5-5" and teller_b["max_tokens"] == storyteller.TELL_TOKENS,
      "the story model with room to think: %r %r" % (teller_b["model"], teller_b["max_tokens"]))
check("Stories:" in "\n".join(x["text"] for x in teller_b["system"]), "the coach rules know about stories")
check(ans and "STORY" not in ans["text"] and ans["text"].endswith("And then the lantern lit itself."),
      "the whole part, without its STORY line: %r" % (ans or {}).get("text"))
check(len(ans["text"].split()) > 200, "not cut to a typed answer's length")
check(ans["speak"] is False and ans["story"] is True, "read out by its reader, not said at once by the app")
check(" ".join(spoken) == ans["text"] and len(spoken) == 14, "read sentence by sentence, all of it: %d" % len(spoken))
check("Story: The Drowned Lantern" in infos(), "the chat says a story began: %r" % infos())
st = mem.story_open()
check(st and st["title"] == "The Drowned Lantern" and st["genre"] == "pirate ghost story"
      and st["narrator"] == "Sarge", "kept as the story being told: %r" % st)
# the keeper: the writers' room, with a schema, planning it all from part one
ku = user_text(kept)
check("STORY KEEPER" in ku and "a new story: plan all of it now" in ku and "lantern lit itself" in ku,
      "the keeper sees what was told")
check(kept["output_config"]["format"]["type"] == "json_schema", "the keeper's reply follows the schema")
check(st["parts"] and st["parts"][0]["summary"].startswith("Wick steals") and st["parts"][0]["n"] == 1,
      "part one recorded")
check(st["last_part"]["text"] == ans["text"], "the last part kept word for word")
check(st["cast"][1]["secret"].startswith("she drowned") and st["cast"][1]["voice"] == "raspy old crone"
      and st["devices"][0]["planted"] == 1 and st["twists"] and len(st["beats"]) == 3,
      "the plan: secrets, voices, guns, twists, beats")
check(st["facts"] == ["Wick wears a cracked brass key"], "the facts to keep true")

# ---- go on, spoken: the deep model all the same, the plan for its eyes only, talked over mid-part -----------------
spoken.clear()
barge_after[0] = 2
r, teller_b, kept = ask("go on", "TONE: urgent whisper\n" + STORY_2 + "\nFACTS: none",
                        keeper(summary="Wick flees along the docks as a familiar voice sings the shanty.",
                               ends_on="the key burned cold"), voice=True)
u = user_text(teller_b)
check(teller_b["model"] == "claude-sonnet-5-5", "a spoken story turn still goes to the story model")
check("max 25 words" not in u and "speech-to-text transcript" in u, "no short spoken answer; the transcript note")
check("FOR YOU ONLY" in u and "SECRET: she drowned the boy's father herself" in u and "the cracked brass key" in u
      and "Next part: Wick is hunted along the docks" in u and "sounds: raspy old crone" in u,
      "the plan rides along, for the teller only")
check("THE LAST PART, WORD FOR WORD" in u and "Sentence 13 of the first part" in u, "the last part word for word")
check("Part 1: Wick steals a lantern" in u and "KEEP THESE TRUE: Wick wears a cracked brass key" in u,
      "what they heard, and what must stay true")
check(r["speak"] is False and spoken == ["The docks were empty.", "Wick ran."], "talked over: it stops: %r" % spoken)
st = mem.story_open()
ex = st["exchanges"][-1]
check(ex["stopped"] and ex["text"] == "The docks were empty. Wick ran.", "what they heard, up to the barge: %r" % ex)
check("they talked over it there" in user_text(kept), "the keeper knows how far they heard")
check(st["parts"][-1]["n"] == 2 and st["last_part"]["text"] == "The docks were empty. Wick ran.", "part two")

# ---- a question about it: answered without spoiling; not a part ---------------------------------------------------
_, teller_b, _ = ask("wait, who was singing?",
                     "TONE: sly\nThe singer? Ah, recruit, ye'll know soon enough. Patience.\nFACTS: none",
                     keeper(kind="answer"))
u = user_text(teller_b)
check("Never spoil a secret" in u and "A what-if" in u and "A change" in u and "Anything about the game" in u
      and "A guess at the mystery" in u and "They want to be in it" in u,
      "the turn rules: questions, what-ifs, changes, guesses, being in it, the game")
st = mem.story_open()
check(len(st["parts"]) == 2 and len(st["exchanges"]) == 3, "an answer is no part, but it is kept")

# ---- a what-if: told, kept apart, never canon ---------------------------------------------------------------------
ask("what if he'd thrown the lantern into the sea?",
    "TONE: musing\nIf he'd thrown it in the sea? The dead would have followed it down. But he didn't.",
    keeper(kind="whatif", whatif="If Wick had thrown the lantern into the sea, the drowned would have followed it "
           "down.", facts=["the drowned follow the lantern"]))
st = mem.story_open()
check(st["whatifs"] and st["whatifs"][0]["q"].startswith("what if he'd thrown") and len(st["parts"]) == 2
      and st["facts"] == ["Wick wears a cracked brass key"], "the what-if kept apart, no canon from it: %r" % st)

# ---- a change: darker, and a lying parrot who gets a voice of his own; the plan and the asks follow it ------------
cast = CAST + [{"name": "Captain Feathers", "who": "a parrot who lies", "want": "rum",
                "secret": "he works for Mother Gull", "voice": ""}]
tones.clear()
ans, _, _ = ask("make it darker, and add a talking parrot who lies",
                "TONE: grim\nDarker it is. The parrot landed on the rail.\n"
                "{Captain Feathers | squawking cheerful liar} \"Ghosts? Lies, all lies!\"\nWick shivered.",
                keeper(summary="Wick meets Captain Feathers, a parrot who swears the ghost is a lie.",
                       ends_on="the parrot laughed", tone="dark, dread-soaked", cast=cast,
                       asks=["darker", "a parrot who lies"]))
check("{" not in ans["text"] and '"Ghosts? Lies, all lies!"' in ans["text"], "the mark is never shown: %r" % ans["text"])
check(('"Ghosts?', "squawking cheerful liar", True) in tones and ("Wick shivered.", "grim", True) in tones,
      "the parrot in his voice, the narrator in the reply's tone: %r" % tones)
st = mem.story_open()
check(st["tone"] == "dark, dread-soaked" and st["asks"] == ["darker", "a parrot who lies"]
      and st["cast"][-1]["name"] == "Captain Feathers" and st["cast"][-1]["voice"] == "squawking cheerful liar",
      "the change goes into the plan, the parrot's voice with it: %r" % st["cast"])
note = st_.note({"mode": "live", "story": st, "offer": None})
check("tone now: dark, dread-soaked" in note and "THEIR STANDING REQUESTS" in note and "a parrot who lies" in note
      and "SECRET: he works for Mother Gull" in note, "the next part carries the change")

# ---- the game in the story: a death since the last part ------------------------------------------------------------
c.banter._moment("died", "Died to Hogger at level 7 in Elwynn Forest")
note = st_.note({"mode": "live", "story": mem.story_open(), "offer": None})
check("IN THEIR GAME SINCE THE LAST PART" in note and "Died to Hogger" in note, "their death, for the next part")

# ---- a fork: the part ends on a choice, their next words are their pick -------------------------------------------
ask("go on",
    "TONE: tense\nThe crypt door stood open. The ship was leaving.\nSTORY: choice the crypt or the ship",
    keeper(summary="Wick must choose between the open crypt and the departing ship.", ends_on="crypt or ship",
           forks=[{"at": 6, "choice": "trust the parrot or not"}]))
st = mem.story_open()
check(st["fork"] == "the crypt or the ship" and st["forks"][0]["at"] == 6, "left at a fork, another planned")
note = st_.note({"mode": "live", "story": st, "offer": None})
check("IN THEIR GAME SINCE THE LAST PART" not in note, "a moment is woven in once")
_, teller_b, kept = ask("the crypt!", "TONE: grim\nThe crypt, then. Down they went.",
                        keeper(summary="Wick goes down into the crypt.", ends_on="the torch died"))
u = user_text(teller_b)
check("FORK: you left them at this choice: the crypt or the ship" in u and "Their pick at the fork" in u
      and "Fork at the end of part 6: trust the parrot or not" in u, "the pick, and the fork ahead in the plan")
st = mem.story_open()
check(st["fork"] == "" and st["picks"] == [{"choice": "the crypt or the ship", "pick": "the crypt!"}]
      and '"pick": "the crypt!"' in user_text(kept), "their pick kept, the keeper bends the plan to it")

# ---- a mystery's guess: judged, kept ---------------------------------------------------------------------------------
ask("it was Mother Gull all along!", "TONE: sly\nWas it now? Look again at the key, recruit.",
    keeper(kind="answer", guess="Mother Gull: wrong, for now"))
st = mem.story_open()
check(st["guesses"] == ["Mother Gull: wrong, for now"] and "THEIR GUESSES AT THE MYSTERY: Mother Gull: wrong" in
      st_.note({"mode": "live", "story": st, "offer": None}), "their guess kept for the teller")

# ---- a question mid-reading: the reading stops where it got to -------------------------------------------------------
A.replies.append("TONE: low\n" + STORY_1)
c.answer_once("go on")
st_.pump(time.time())
check(st_.reading(), "a long part is still being read")
A.replies += [keeper(summary="The fog part, cut short."), "TONE: gruff\nNorth, recruit.\nFACTS: none",
              keeper(kind="other")]
c.answer_once("hold on, where's the mine?")
read_all()
st = mem.story_open()
cut = [x for x in st["exchanges"] if x["q"] == "go on"][-1]
check(cut["stopped"] and cut["text"].startswith("Sentence 1 of the first part") and len(cut["text"]) < len(STORY_1),
      "cut where they stopped hearing it: %r" % cut["text"][:80])

# ---- the story holds through a fight and a death -------------------------------------------------------------------
frame(c="1")
check(st_.hold() == "a fight", "a fight holds it")
frame(c="0", d="1")
check(st_.hold() == "their death", "a death holds it")
frame(c="0", d="0")
check(st_.hold() is None, "alive and calm: it reads on")

# ---- a flight carries it on, sized to land with it --------------------------------------------------------------------
mem.story_put(st["id"], {"t1": time.time() - 100})
frame(tx="1", fd="Ironforge")
c.route.last_route, c.route.t = {"segments": [{"mode": "fly", "s": 120}]}, time.time()
check("landing in about 120 seconds" in st_.game_lines(mem.story_open()) and "about 255 words" in
      st_.game_lines(mem.story_open()), "the part sized to the flight: %r" % st_.game_lines(mem.story_open()))
said.clear()
st_.observe([Trigger("flight_taken", {}, 3)])
A.replies += ["TONE: easy\nRight, where were we. {Wick} \"I'm not afraid.\"\nHe was.",
              keeper(summary="On the road again, Wick swears he isn't afraid.", ends_on="he was")]
n0 = len(A.bodies)
c.cfg["story_flights"] = False
st_.tick()
check(len(A.bodies) == n0 and st_.flight is None, "flights carry nothing on with it switched off")
c.cfg["story_flights"] = True
st_.observe([Trigger("flight_taken", {}, 3)])
st_.tick()
read_all()
u = user_text(A.bodies[n0])
check("THEY JUST TOOK A FLIGHT to Ironforge" in u and "landing in about" in u, "told unasked, for the flight")
msg = next(m for m in said if m.get("kind") == "banter")
check(msg["story"] and msg["speak"] is False and msg["text"] == "Right, where were we. \"I'm not afraid.\"\nHe was.",
      "an aside that is the story's: %r" % msg)
check(mem.story_open()["parts"][-1]["summary"].startswith("On the road again"), "and kept like any part")
frame(tx="0")

# ---- while a part was just told, the quiet-moment asides wait ------------------------------------------------------
b = c.banter
c.push([], gs)
c.last_call, c.said_t = time.time() - 120, time.time() - 120
b.since, b.wait_s, b.moment = time.time() - 10, 1.0, None
check(st_.hush() and not b._due(time.time()), "no aside right after a part")
mem.story_put(st["id"], {"t1": time.time() - storyteller.HUSH_S - 5})
b.since, b.wait_s = time.time() - 10, 1.0
check(b._due(time.time()), "the aside is due again once the story rests")

# ---- the rest offered: an aside offers it once it waited, a greeting too; taking the offer picks it up ------------
mem.story_put(st["id"], {"t1": time.time() - storyteller.LIVE_S - 60})
shapes = st_.offer_shapes("flying")
check(len(shapes) == 1 and "The Drowned Lantern" in shapes[0][0] and shapes[0][1] == 4,
      "the rest offered, likelier while flying: %r" % shapes)
check("The Drowned Lantern" in st_.greeting_line() and "he was" in st_.greeting_line(), "a greeting offers the rest")
check(c.stories.turn("where now?", []) is None, "a story waiting: an ordinary question is still ordinary")
offer = "Ye never heard what became of Wick, did ye? Want the rest?"
c.emit({"kind": "banter", "text": offer, "speak": True, "t": time.time()})
st_.offered(shapes[0][0], offer)
t = st_.turn("yeah!", list(c.convo))
check(t and t["mode"] == "resume" and t["offer"]["kind"] == "more", "yes to the offer picks it up: %r" % t)
check("They last heard it 21 minutes ago" in st_.note(t), "and opens with where they left it")

# ---- enough: it ends; the next question is ordinary ----------------------------------------------------------------
ask("enough of the story for now", "TONE: gruff\nAye, we'll leave the lad there, recruit.\nSTORY: end",
    keeper(kind="other", cast=cast))
check(mem.story_open() is None and mem.stories_told()[0]["status"] == "ended", "ended")
check("Story ended: The Drowned Lantern" in infos(), "the chat says so")
A.replies.append("TONE: gruff\nEast, recruit.\nFACTS: none")
c.answer_once("where now?")
check("STORYTELLING" not in user_text(A.bodies[-1]), "no story note once it's over")

# ---- a new story offered in an aside, taken: begins (the offer quoted to the teller) -------------------------------
check(st_.offer_shapes("questing") == [(storyteller.OFFER_NEW, 1)], "a new story offered now and then")
offer = "Ever hear of the Widow of Ladder Hill? Nasty business. Want it?"
c.emit({"kind": "banter", "text": offer, "speak": True, "t": time.time()})
st_.offered(storyteller.OFFER_NEW, offer)
check(st_.offer_shapes("flying") == [], "not offered again for a while")
_, teller_b, _ = ask("go on then",
                     "TONE: hushed\nThe widow kept a lamp in her window for thirty years. Nobody asked why. "
                     "Then one night it went out.\nSTORY: begin The Widow's Lamp | horror | A widow's lamp goes out.",
                     keeper(summary="The widow's lamp goes out after thirty years.", ends_on="the lamp went out"))
check('you offered: "Ever hear of the Widow' in user_text(teller_b), "the teller knows what it offered")
told = mem.stories_told()
check(told[0]["title"] == "The Widow's Lamp" and told[0]["status"] == "open" and told[1]["status"] == "ended",
      "the new story is the one told: %r" % [(x["title"], x["status"]) for x in told])

# ---- in the app, a reading paces itself on a thread of its own, and the keeper follows it -----------------------------
st_.reader_thread = True
A.replies += ["TONE: hushed\nThe lamp stayed dark. Something knocked.",
              keeper(summary="Something knocks at the dark window.", ends_on="something knocked")]
n0 = len(A.bodies)
c.answer_once("go on")
end = time.time() + 10
while (st_.reading() or len(A.bodies) < n0 + 2) and time.time() < end:
    time.sleep(0.05)
check(not st_.reading() and mem.story_open()["parts"][-1]["summary"].startswith("Something knocks"),
      "read out on its own thread, then kept")
st_.reader_thread = False

# ---- in its own voice when no character is played --------------------------------------------------------------------
brief = c.cfg["persona"]
c.cfg["persona"] = ""
check(storyteller.TELL_PLAIN in st_.note({"mode": "begin", "story": None, "offer": None}), "the coach's own voice")
c.cfg["persona"] = brief

# ---- the keeper waits when there is no model to ask ------------------------------------------------------------------
n0 = len(A.bodies)
c.llm.enabled = False
check(st_.keep({"id": told[0]["id"], "q": "", "told": "x", "stopped": False, "new": False, "t": time.time()}) is None
      and len(A.bodies) == n0, "no model: no keeper call")
c.llm.enabled = True

# ---- kept across restarts, checked on load; forget everything forgets them -------------------------------------------
again = memory_mod.Memory(path)
check([x["title"] for x in again.stories_told()] == ["The Widow's Lamp", "The Drowned Lantern"]
      and again.story_open()["title"] == "The Widow's Lamp", "kept on disk")
lantern = again.stories_told()[1]
check(lantern["cast"][-1]["secret"] == "he works for Mother Gull" and lantern["whatifs"] and lantern["picks"]
      and lantern["guesses"] and lantern["cast"][-1]["voice"] == "squawking cheerful liar"
      and lantern["parts"][-1]["n"] >= 5,
      "with its plan and what was told: %r" % lantern["parts"])
bond = os.path.join(tmp, "coach_bond.json")
with open(bond, encoding="utf-8") as fh:
    d = json.load(fh)
d["stories"] += [{"id": "s9"}, "junk", {"id": "x", "title": "No id"},
                 dict(d["stories"][0], id="s7", status="open", title="Older open one", cast="junk", forks=[{"at": 2}],
                      parts=[{"summary": ""}, {"n": "2", "summary": "ok"}], t1=float("inf"))]
with open(bond, "w", encoding="utf-8") as fh:
    json.dump(d, fh)
odd = memory_mod.Memory(path)
rows = odd.stories_told()
check([x["title"] for x in rows] == ["Older open one", "The Widow's Lamp", "The Drowned Lantern"],
      "a story without an id or title is dropped: %r" % [x["title"] for x in rows])
check(rows[0]["cast"] == [] and rows[0]["forks"] == [] and rows[0]["t1"] == 0.0
      and rows[0]["parts"] == [{"summary": "ok", "ends_on": "", "n": 2, "t": 0.0}], "its parts checked: %r" % rows[0])
check(sum(x["status"] == "open" for x in rows) == 1 and odd.story_open()["title"] == "Older open one",
      "one story told at a time")
check(odd.next_story == 8, "new ids never reuse a kept one: %r" % odd.next_story)
odd.remove("all")
check(odd.stories_told() == [] and memory_mod.Memory(path).stories_told() == [], "forget everything")

srv.shutdown()
print("OK")
