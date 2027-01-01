"""AI tags with a stand-in for the API (no network, no key needed)."""
from __future__ import annotations

import time

from app import ai
from tests.conftest import scan


def fake_call(calls):
    def call(key, model, image, context):
        calls.append((key, model, context))
        name = context.splitlines()[0].lower()
        if "raccoon" in name:
            tags = ["Trash Panda", "raccoon", "animal", "animal"]
            desc = "A raccoon figure."
        elif "dice_tower" in name:
            tags = ["dice tower", "dice roller", "tabletop gaming"]
            desc = "A castle dice tower."
        else:
            tags = ["figure"]
            desc = "Something."
        if model != "claude-haiku-5-5":
            tags = tags + ["from " + model]
        extra = {"title": "Trash Bandit" if "raccoon" in name else "", "category": "gaming" if "dice" in name else "figure",
                 "is_part": "head" in name, "part_of": "border collie figure" if "head" in name else "",
                 "creator": "Some Designer" if "some designer" in context.lower() else "",
                 "unclear": "dragon" in name, "mature": "myers" in name}
        return {"description": desc, "tags": [ai.clean_tag(t) for t in dict.fromkeys(tags)], "extra": extra,
                "in_tokens": 1000, "out_tokens": 100}
    return call


def run(client, path="/api/ai/run", body=None):
    r = client.post(path, json=body or {})
    assert r.status_code == 200, r.text
    t = client.app_state_tagger
    t.wait(10)
    assert not t.is_running()
    return t.progress


def distinct_pictures(state):
    """The synthetic files draw alike; give each a picture of its own (exact copies keep sharing one)."""
    db = state.db
    for r in db.query("SELECT id, hash FROM files"):
        name = f"pic-{r['hash'][:12]}.webp"
        (state.cfg.thumbs_dir / name).write_bytes(b"RIFF fake")
        db.execute("UPDATE files SET thumb=?, thumbs=? WHERE id=?",
                   (name, f'[{{"kind": "plate", "n": 1, "thumb": "{name}"}}]', r["id"]))


def setup(client, library):
    scan(client, [str(library)])
    state = client.app.app.state if hasattr(client.app, "app") else client.app.state
    distinct_pictures(state)
    client.app_state_tagger = state.tagger
    calls = []
    state.tagger.call = fake_call(calls)
    return calls


def test_key_is_never_sent_back(client, library):
    setup(client, library)
    assert client.post("/api/ai/run", json={}).status_code == 400  # no key yet
    r = client.put("/api/settings", json={"ai_api_key": "sk-ant-secret-key-1234"})
    assert r.status_code == 200
    assert "secret" not in r.text
    s = client.get("/api/settings").json()
    assert "ai_api_key" not in s and s["ai_key_hint"] == "…1234"
    assert "ai_api_key" not in s["defaults"]
    # saving other settings with an empty key field keeps the key
    client.put("/api/settings", json={"ai_api_key": "", "ai_auto": True})
    assert client.get("/api/settings").json()["ai_key_hint"] == "…1234"
    client.put("/api/settings", json={"ai_clear_key": True})
    assert client.get("/api/settings").json()["ai_key_hint"] == ""


def test_tagging_search_and_edits(client, library):
    calls = setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000"})
    before = client.get("/api/ai").json()
    assert before["pending"] > 0 and before["tagged"] == 0
    p = run(client)
    assert p["status"] == "done" and p["errors"] == 0 and p["done"] == p["total"] == before["pending"]
    assert p["cost"] > 0
    n_calls = len(calls)
    # each unique picture once: the exact-duplicate dragon download didn't cost a second request
    assert n_calls == before["pending"]
    # running again does nothing new
    assert run(client)["total"] == 0 and len(calls) == n_calls

    # found only through its tags: card says why
    r = client.get("/api/search", params={"q": "trash panda"}).json()
    assert len(r["groups"]) == 1
    g = r["groups"][0]
    assert "raccoon" in g["title"].lower() and g["tag_only"] and g["matched"] == ["trash panda"]
    assert g["ai"]["description"] == "A raccoon figure." and g["ai"]["tags"][:3] == ["trash panda", "raccoon", "animal"]

    # a name match ranks above a tag-only match and doesn't show "matched"
    r = client.get("/api/search", params={"q": "dice tower"}).json()
    assert r["groups"][0]["title"].lower().startswith("dice tower")
    assert not r["groups"][0]["tag_only"] and "matched" not in r["groups"][0]

    # file details carry the tags and which AI wrote them
    fid = g["files"][0]["id"]
    f = client.get(f"/api/files/{fid}").json()
    assert f["ai"]["model_name"] == "Haiku 5.5" and "raccoon" in f["ai"]["tags"]

    # hand edits: remove a wrong tag, add one; they survive a re-run with a new prompt version
    r = client.put("/api/tags", json={"file_ids": [fid], "add": ["Garbage Gremlin"], "remove": ["animal"]})
    assert r.status_code == 200
    t = r.json()["ai"]["tags"]
    assert "animal" not in t and "garbage gremlin" in t and r.json()["ai"]["mine"] == ["garbage gremlin"]
    assert client.get("/api/search", params={"q": "gremlin"}).json()["groups"][0]["files"][0]["id"] == fid
    assert not [x for x in client.get("/api/search", params={"q": "animal"}).json()["groups"]
                if any(ff["id"] == fid for ff in x["files"])]
    old = ai.PROMPT_VER
    try:
        ai.PROMPT_VER = old + 1
        run(client)
        t = client.get(f"/api/files/{fid}").json()["ai"]["tags"]
        assert "animal" not in t and "garbage gremlin" in t
    finally:
        ai.PROMPT_VER = old


def test_compare_models(client, library):
    setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000"})
    run(client, body={"limit": 3})
    assert client.get("/api/ai").json()["tagged"] == 3
    run(client, "/api/ai/compare", {"model": "claude-sonnet-5-5", "n": 2})
    r = client.get("/api/ai/compare", params={"model": "claude-sonnet-5-5"}).json()
    assert len(r["rows"]) == 2
    row = r["rows"][0]
    assert "from claude-sonnet-5-5" in row["b"]["tags"] and "from claude-sonnet-5-5" not in row["a"]["tags"]
    assert row["b"]["cost"] > row["a"]["cost"]
    # search keeps using the chosen model's tags
    assert not client.get("/api/search", params={"q": "from claude"}).json()["groups"]


def test_bad_key_stops_the_run(client, library):
    setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-bad-0000000"})
    tagger = client.app_state_tagger

    def bad(*a):
        raise ai.AIError("401: invalid x-api-key", 401)
    tagger.call = bad
    p = run(client)
    assert p["status"] == "failed" and "401" in p["message"]
    assert client.get("/api/ai").json()["failed"] == 0  # nothing recorded as a bad picture


def test_auto_tag_after_scan(client, library):
    setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000", "ai_auto": True})
    from tests.conftest import make_stl
    make_stl(library / "3DPrint" / "Dump" / "new_raccoon_buddy.stl", 7)
    tagger = client.app_state_tagger
    tagger.start()   # tag what's there, so only the new file is left
    tagger.wait(10)
    scan(client, [str(library)])
    # the first run already left status "done": wait for the run the scan starts, not that one
    for _ in range(200):
        if tagger.progress.get("label") == "new files" and tagger.progress.get("status") == "done":
            break
        time.sleep(0.05)
    tagger.wait(10)
    assert tagger.progress["label"] == "new files" and tagger.progress["done"] >= 1


def test_extra_fields_filters_and_search(client, library):
    calls = setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000"})
    run(client)
    # the AI sees the whole folder path, so it can read the creator from it
    assert any("Patreon/Some Designer" in c[2] for c in calls)
    b = client.get("/api/browse").json()
    collie = next(g for g in b["groups"] if g["title"].lower().startswith("border collie pre painted"))
    assert collie["ai"]["creator"] == "Some Designer" and collie["ai"]["category"] == "figure"
    head = next(g for g in b["groups"] if "pointy" in g["title"].lower())
    assert head["ai"]["is_part"] and head["ai"]["part_of"] == "border collie figure"
    # kind filters
    kinds = lambda k: {g["title"] for g in client.get("/api/browse", params={"kind": k}).json()["groups"]}
    assert any("Dice Tower" in t for t in kinds("gaming")) and not any("Collie" in t for t in kinds("gaming"))
    assert all("Collie" in t for t in kinds("part")) and kinds("part")
    assert any("Dragon" in t or "dragon" in t for t in kinds("unclear"))
    assert any("Myers" in t for t in kinds("mature"))
    # AI title and creator are searchable
    assert client.get("/api/search", params={"q": "trash bandit"}).json()["groups"][0]["ai"]["title"] == "Trash Bandit"
    # hide mature
    client.put("/api/settings", json={"hide_mature": True})
    assert not any("Myers" in g["title"] for g in client.get("/api/browse").json()["groups"])
    assert not client.get("/api/search", params={"q": "myers"}).json()["groups"]


def test_request_shape_per_model(monkeypatch):
    sent = []

    def fake_post(key, body, timeout):
        sent.append(body)
        return {"content": [{"type": "thinking", "thinking": "..."},
                            {"type": "tool_use", "name": "record_model", "input": {
                                "title": "X", "description": "d", "tags": ["A", "a"], "category": "weird",
                                "is_part": False, "part_of": "ignored", "creator": "", "unclear": False,
                                "mature": False}}],
                "usage": {"input_tokens": 5, "output_tokens": 6}, "stop_reason": "tool_use"}
    monkeypatch.setattr(ai, "_post", fake_post)
    r = ai.call_claude("k", "claude-haiku-5-5", b"RIFF", "ctx")
    assert sent[0]["tool_choice"] == {"type": "tool", "name": "record_model"}
    assert r["tags"] == ["a"] and r["extra"]["category"] == "other" and r["extra"]["part_of"] == ""
    # Sonnet / Opus 5.5 reject forced tool use: auto + strict tool + room to think
    ai.call_claude("k", "claude-sonnet-5-5", b"RIFF", "ctx")
    b = sent[1]
    assert b["tool_choice"] == {"type": "auto"} and b["tools"][0]["strict"] is True
    assert b["tools"][0]["input_schema"]["additionalProperties"] is False and b["max_tokens"] >= 2000

    def no_tool(key, body, timeout):
        return {"content": [{"type": "text", "text": "hmm"}], "usage": {}, "stop_reason": "max_tokens"}
    monkeypatch.setattr(ai, "_post", no_tool)
    try:
        ai.call_claude("k", "claude-sonnet-5-5", b"RIFF", "ctx")
        raise AssertionError("should fail")
    except ai.AIError as e:
        assert "max_tokens" in str(e)


def test_markup_in_a_reply_never_shows():
    """A card said: by Vunk</creator> <parameter name="unclear">false (2026-12-31)."""
    assert ai.plain('Vunk</creator>\n<parameter name="unclear">false') == "Vunk"
    assert ai.plain("Fish < 20 cm <3") == "Fish < 20 cm <3" and ai.plain(None) == ""


def test_markup_already_saved_is_cleaned_when_read(client, library):
    import json
    db = client.app.app.state.db if hasattr(client.app, "app") and hasattr(client.app.app.state, "db") else None
    if db is None:
        from app.db import Database
        db = Database(client.cfg.data_dir / "printlibrary.db")
    db.execute("INSERT INTO ai_captions(image, model, prompt_ver, description, tags, extra, created) VALUES('x', 'm', 1, 'A toy', '[]', ?, 1)",
               (json.dumps({"creator": 'Vunk</creator> <parameter name="unclear">false', "mature": False}),))
    assert ai.captions_for(db, {"x"}, "m")["x"]["extra"] == {"creator": "Vunk", "mature": False}


def test_search_by_creator_puts_unknown_last():
    import app.search as se
    groups = [{"title": t, "ai": {"creator": c} if c else None, "designer": None} for t, c in (("a", ""), ("z", "Vunk"), ("b", "Vunk"), ("c", "Ann"))]
    assert se.by_creator(groups) == [groups[3], groups[2], groups[1], groups[0]]


def test_sorting_goes_by_the_name_on_the_card():
    from app.search import title
    assert title({"title": "Plate 1 final", "ai": {"title": "Happy Owl"}}) == "happy owl"
    assert title({"title": "Frankenstein Vunk Flexi", "ai": {"title": "Green Monster"}}) == "frankenstein vunk flexi"
    assert title({"title": "x1", "ai": None}) == "x1"


def test_a_new_prompt_is_only_paid_for_when_asked(client, library):
    """After an update with a new prompt, a scan must not redo the whole library by itself."""
    from tests.conftest import make_stl
    setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000", "ai_auto": True})
    tagger, old = client.app_state_tagger, ai.PROMPT_VER
    run(client)
    try:
        ai.PROMPT_VER = old + 1
        s = client.get("/api/ai").json()
        assert s["pending"] == s["redo"] > 1 and s["tagged"] == 0
        make_stl(library / "3DPrint" / "Dump" / "new_raccoon_buddy.stl", 7)
        scan(client, [str(library)])
        for _ in range(200):
            if tagger.progress.get("label") == "new files" and tagger.progress.get("status") == "done":
                break
            time.sleep(0.05)
        assert tagger.progress["label"] == "new files" and tagger.progress["done"] == 1
        assert client.get("/api/search", params={"q": "trash panda"}).json()["groups"]      # the older tags still work
        run(client)                                                                          # Tag everything
        s = client.get("/api/ai").json()
        assert s["pending"] == 0 == s["redo"]
    finally:
        ai.PROMPT_VER = old


def test_what_was_just_tagged_comes_first(client, library):
    setup(client, library)
    client.put("/api/settings", json={"ai_api_key": "sk-ant-test-0000000"})
    assert client.get("/api/browse", params={"sort": "tagged"}).json()["total_groups"] == 0
    run(client, body={"limit": 2})
    some = client.get("/api/browse", params={"sort": "tagged"}).json()
    every = client.get("/api/browse").json()["total_groups"]
    assert 1 <= some["total_groups"] < every                                # only what it did, not the whole library
    run(client)
    at = [g["ai"]["at"] for g in client.get("/api/browse", params={"sort": "tagged"}).json()["groups"]]
    assert len(at) > some["total_groups"] and at == sorted(at, reverse=True)


def test_by_designer_and_by_holiday(client, library):
    from app.search import designer_key
    setup(client, library)
    db = client.app.app.state.db if hasattr(client.app, "app") else client.app.state.db
    pics = [r["thumb"] for r in db.query("SELECT DISTINCT thumb FROM files WHERE thumb IS NOT NULL ORDER BY id")]
    made = [("Stephen Wolf", ["ghost", "halloween"]), ("StephenWolf", ["heart", "valentines day"]), ("stephen_wolf", ["egg"]), ("Vunk", ["santa", "xmas"]), ("", ["box"])]
    import json
    for pic, (who, tags) in zip(pics, made):
        db.execute("INSERT INTO ai_captions(image, model, prompt_ver, description, tags, extra, created) VALUES(?, ?, 3, 'x', ?, ?, 1)",
                   (pic, ai.MODELS[0]["id"], json.dumps(tags), json.dumps({"creator": who})))
    db.execute("UPDATE files SET designer=NULL")

    def n(**kw):
        return client.get("/api/browse", params=kw).json()["total_groups"]
    got = client.get("/api/designers").json()
    assert [d["key"] for d in got["designers"]] == ["stephenwolf", "vunk"] and got["unknown"] >= 1
    assert got["unknown"] + sum(d["n"] for d in got["designers"]) == n()                     # everybody is somewhere, once
    for d in got["designers"]:
        assert n(designer=d["key"]) == d["n"]
    assert n(designer="?") == got["unknown"] and n(designer="nobody") == 0
    assert client.get("/api/search", params={"q": ".3mf", "designer": "vunk"}).json()["total_groups"] <= n(designer="vunk")
    each = {h: n(kind=f"holiday:{h}") for h in ai.HOLIDAYS}
    assert each["Halloween"] >= 1 and each["Valentine's Day"] >= 1 and each["Christmas"] >= 1 and each["Easter"] == 0
    assert n(kind="holiday:") == sum(each.values())
    assert designer_key("Stephen Wolf") == "stephenwolf" and designer_key("日本") == "日本" and designer_key("!!!") == "!!!"


def test_ways_to_write_a_holiday():
    for tag, name in (("valentine's day", "Valentine's Day"), ("valentines", "Valentine's Day"), ("saint patrick's day", "St Patrick's Day"), ("st. patricks day", "St Patrick's Day"),
                      ("fourth of july", "4th of July"), ("mothers day", "Mother's Day"), ("mother\u2019s day", "Mother's Day")):
        assert ai.is_holiday(tag, name) and ai.is_holiday(tag), tag
    assert not ai.is_holiday("father's day", "Mother's Day") and not ai.is_holiday("ghost") and not ai.is_holiday("halloween town")
