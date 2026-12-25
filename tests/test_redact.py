import pytest

from triageai.redact import redact


@pytest.mark.parametrize("text, gone", [
    ("mail jo.b+x@mail.example.co.uk now", "jo.b"),
    ("token ghp_" + "a1" * 18, "a1a1"),
    ("key AKIA" + "ABCDEFGHIJKLMNOP", "ABCDEFG"),
    ("API_KEY = 'supersecretvalue'", "supersecret"),
    ("postgres://bob:hunter2@db/x", "hunter2"),
    ("File /home/alice/app.py", "alice"),
    (r"C:\Users\alice\app.py", "alice"),
    ("thanks @some-user!", "some-user"),
    ("by :user:`someone`", "someone"),
    ("Merge pull request #1 from someone/fix", "someone"),
    ("-----BEGIN RSA PRIVATE KEY-----\nabcd\n-----END RSA PRIVATE KEY-----", "abcd"),
])
def test_removes_personal_data(text, gone):
    assert gone not in redact(text)


@pytest.mark.parametrize("text", [
    "```\n@fixture\ndef f(): ...\n```", "use `@fixture` here", "@pytest.fixture", "@property",
    "Fixed #123 in src/_pytest/python.py",
])
def test_keeps_technical_text(text):
    assert redact(text) == text


def test_empty_and_nul():
    assert redact(None) == ""
    assert redact("a\x00b") == "ab"
