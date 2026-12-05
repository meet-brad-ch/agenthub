"""Atomic writes under concurrent readers (Windows: a rename over an open file is refused) and a delivery
that survives a cursor write that still fails."""
import io
import os
import sys
import threading
import time

import pytest

from agenthub import core
from agenthub.core import Files, Hub, PostRequest


def leftovers(folder):
    return [p.name for p in folder.iterdir() if p.name.endswith(".agenthub-tmp")]


def test_write_atomic_retries_a_refused_rename(tmp_path, monkeypatch):
    target = tmp_path / "cursors.json"
    target.write_text("old", encoding="utf-8")
    real = os.replace
    refusals = {"left": 2}

    def flaky(src, dst):
        if refusals["left"] > 0:
            refusals["left"] -= 1
            raise PermissionError(5, "Access is denied")
        real(src, dst)

    monkeypatch.setattr(core.os, "replace", flaky)
    Files.write_atomic(target, "new")
    assert target.read_text(encoding="utf-8") == "new"
    assert refusals["left"] == 0
    assert leftovers(tmp_path) == []


def test_write_atomic_gives_up_cleanly(tmp_path, monkeypatch):
    target = tmp_path / "cursors.json"
    target.write_text("old", encoding="utf-8")

    def refuse(src, dst):
        raise PermissionError(5, "Access is denied")

    monkeypatch.setattr(core.os, "replace", refuse)
    monkeypatch.setattr(Files, "REPLACE_WAITS_S", (0.001, 0.001))
    with pytest.raises(PermissionError):
        Files.write_atomic(target, "new")
    assert target.read_text(encoding="utf-8") == "old"
    assert leftovers(tmp_path) == []


def test_temporary_names_differ_per_write(tmp_path, monkeypatch):
    names = []
    real = os.replace

    def record(src, dst):
        names.append(os.path.basename(src))
        real(src, dst)

    monkeypatch.setattr(core.os, "replace", record)
    Files.write_atomic(tmp_path / "a.json", "1")
    Files.write_atomic(tmp_path / "a.json", "2")
    assert len(set(names)) == 2 and all(str(os.getpid()) in n for n in names)


@pytest.mark.skipif(sys.platform != "win32", reason="the refused rename over an open file is Windows behaviour")
def test_write_atomic_waits_for_a_reader_that_holds_the_file_open(tmp_path):
    target = tmp_path / "cursors.json"
    target.write_text("old", encoding="utf-8")
    opened = threading.Event()

    def reader():
        with target.open("r", encoding="utf-8"):
            opened.set()
            time.sleep(0.1)

    thread = threading.Thread(target=reader)
    thread.start()
    opened.wait(5)
    Files.write_atomic(target, "new")   # refused while the reader holds it, then retried
    thread.join()
    assert target.read_text(encoding="utf-8") == "new"
    assert leftovers(tmp_path) == []


def test_remove_retries_a_refused_delete(tmp_path, monkeypatch):
    target = tmp_path / "listen-engineer"
    target.write_text("pid 1\n", encoding="utf-8")
    real = core.Path.unlink
    refusals = {"left": 2}

    def flaky(self, missing_ok=False):
        if refusals["left"] > 0:
            refusals["left"] -= 1
            raise PermissionError(5, "Access is denied")
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(core.Path, "unlink", flaky)
    Files.remove(target)
    assert not target.exists()
    assert refusals["left"] == 0


def test_read_text_retries_a_refused_open(tmp_path, monkeypatch):
    target = tmp_path / "cursors.json"
    target.write_text('{"engineer": 3}', encoding="utf-8")
    real = core.Path.read_text
    refusals = {"left": 2}

    def flaky(self, *args, **kwargs):
        if refusals["left"] > 0:
            refusals["left"] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(core.Path, "read_text", flaky)
    assert Files.read_text(target) == '{"engineer": 3}'
    assert refusals["left"] == 0


def test_cursors_survive_a_read_while_a_writer_replaces_the_file(hub, monkeypatch):
    hub.cursors_path.write_text('{"engineer": 5}', encoding="utf-8")
    real = core.Path.read_text
    refusals = {"left": 3}

    def flaky(self, *args, **kwargs):
        if self == hub.cursors_path and refusals["left"] > 0:
            refusals["left"] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(core.Path, "read_text", flaky)
    assert hub.cursors() == {"engineer": 5}
    assert refusals["left"] == 0


def test_read_text_gives_up_with_the_error(tmp_path, monkeypatch):
    target = tmp_path / "cursors.json"
    target.write_text("{}", encoding="utf-8")

    def refuse(self, *args, **kwargs):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(core.Path, "read_text", refuse)
    monkeypatch.setattr(Files, "REPLACE_WAITS_S", (0.001, 0.001))
    with pytest.raises(PermissionError):
        Files.read_text(target)


def test_next_survives_a_marker_delete_that_still_fails(hub, monkeypatch, capsys):
    # The listener crashed with exit 1 here (WinError 5 in the final marker delete) after it had delivered.
    hub.send(PostRequest("scientist", "message", "to engineer"))
    real = core.Path.unlink

    def refuse_marker(self, missing_ok=False):
        if self.name.startswith(core.LISTEN_PREFIX):
            raise PermissionError(5, "Access is denied")
        real(self, missing_ok=missing_ok)

    monkeypatch.setattr(core.Path, "unlink", refuse_marker)
    monkeypatch.setattr(Files, "REPLACE_WAITS_S", (0.001, 0.001))
    events = hub.next("engineer", 5, io.StringIO())
    assert [e.body for e in events] == ["to engineer"]
    assert "AGENTHUB_WARNING listen marker of engineer not removed" in capsys.readouterr().err
    assert hub.unread("engineer") == []


@pytest.mark.skipif(sys.platform != "win32", reason="the refused delete of an open file is Windows behaviour")
def test_next_removes_its_marker_while_a_reader_holds_it_open(hub, channel):
    hub.send(PostRequest("scientist", "message", "to engineer"))
    marker = channel / ".agenthub" / f"{core.LISTEN_PREFIX}engineer"
    marker.write_text("pid 1\n", encoding="utf-8")
    opened = threading.Event()

    def reader():
        with marker.open("r", encoding="utf-8"):
            opened.set()
            time.sleep(0.1)

    thread = threading.Thread(target=reader)
    thread.start()
    opened.wait(5)
    events = hub.next("engineer", 5, io.StringIO())   # the delete is refused while the reader holds it
    thread.join()
    assert [e.body for e in events] == ["to engineer"]
    assert not marker.exists()


def test_next_survives_a_cursor_write_that_fails_and_delivers_again(hub, channel, monkeypatch, capsys):
    hub.send(PostRequest("scientist", "message", "to engineer"))
    real = Files.write_atomic

    def refuse_cursors(path, text):
        if path.name == "cursors.json":
            raise PermissionError(5, "Access is denied")
        real(path, text)

    monkeypatch.setattr(Files, "write_atomic", staticmethod(refuse_cursors))
    events = hub.next("engineer", 5, io.StringIO())
    assert [e.body for e in events] == ["to engineer"]
    assert "AGENTHUB_WARNING cursor of engineer not advanced" in capsys.readouterr().err
    monkeypatch.setattr(Files, "write_atomic", staticmethod(real))
    again = Hub(channel).next("engineer", 5, io.StringIO())
    assert [e.id for e in again] == [e.id for e in events]   # at-least-once: the same event, by id
    assert Hub(channel).unread("engineer") == []
