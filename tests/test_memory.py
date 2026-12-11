from telegrammar import Memory, Recorder


def test_messages_memories_and_kv(tmp_path):
    m = Memory(tmp_path, "shop")
    rid = m.begin("chat", "hello")
    m.done(rid, True, 55)
    m.owner("hi there", 54, "7")
    rows = m.recent(0)
    assert [(r["who"], r["text"], r["status"]) for r in rows] == [
        ("shop", "hello", "sent"), ("owner", "hi there", "sent")]
    assert m.forget(m.remember("note one")) and m.memories() == []
    m.kv_set("telegram_offset", 12)
    assert m.kv_get("telegram_offset") == "12" and m.kv_get("x") is None


def test_a_recorder_in_another_process_never_raises(tmp_path):
    rec = Recorder(Memory(tmp_path, "shop"), "alerts")
    rid = rec.begin("disk is full")
    rec.done(rid, True, 9)
    assert Memory(tmp_path, "shop").recent(0)[0]["source"] == "alerts"
    bad = Recorder(Memory(tmp_path / "missing" / "deeper", "shop"), "alerts")
    bad.memory.path = tmp_path / "no" / "such" / "chat.db"
    bad.memory.close()
    assert bad.begin("x") is None and bad.memory.gap_ms() is not None
