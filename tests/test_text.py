"""The pure text rules: bubbles, scrubbing, repeats, mentions."""
from telegrammar.text import (REDACTED, mentions, norm, parts_of, reply_parts, scrub,
                              split_bubble, split_text)


def test_blank_lines_make_bubbles_and_lines_inside_a_block_stay_together():
    assert reply_parts("hey\n\nNEAR's up $8.\nZEC's flat.\n\n") == [
        "hey", "NEAR's up $8.\nZEC's flat."]


def test_a_long_block_is_cut_at_sentence_ends():
    text = " ".join(["This is one sentence that runs on a while."] * 12)
    parts = split_bubble(text, 120)
    assert all(len(p) <= 120 for p in parts) and " ".join(parts) == text


def test_more_than_max_parts_join_the_last_bubble():
    out = reply_parts("\n\n".join(f"b{i}" for i in range(9)), max_parts=4)
    assert out[:3] == ["b0", "b1", "b2"] and out[3] == "b3\n\nb4\n\nb5\n\nb6\n\nb7\n\nb8"


def test_secrets_never_leave():
    token = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    assert REDACTED in scrub(f"token {token}") and token not in scrub(f"token {token}")
    assert REDACTED in scrub("key 0x" + "ab" * 32)
    assert parts_of(f"x {token}") == (f"x {REDACTED}",)


def test_split_text_keeps_every_piece_under_the_limit():
    pieces = split_text("word " * 2000, 500)
    assert all(len(p) <= 500 for p in pieces)


def test_norm_and_mentions():
    assert norm("One sec, checking NEAR...") == norm("one sec,  checking near")
    assert mentions("I set it to $1,400", "1400")
    assert mentions("paused NEAR", "near") and not mentions("nearly there", "NEAR")
