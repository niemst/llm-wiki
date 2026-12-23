"""A build writes only what changed and leaves the old site usable."""

from __future__ import annotations

import os
import re
from datetime import datetime

import pytest

from llmwiki import build, site_update

SESSION = """---
title: "Session: {slug}"
slug: {slug}
project: {project}
date: 2026-04-09
started: 2026-04-09T10:00:00Z
model: claude-sonnet-4-6
---

# Session: {slug}

{body}
"""


@pytest.fixture
def site(tmp_path, monkeypatch):
    raw = tmp_path / "raw"
    (raw / "sessions").mkdir(parents=True)
    monkeypatch.setattr(build, "RAW_DIR", raw)
    monkeypatch.setattr(build, "RAW_SESSIONS", raw / "sessions")
    monkeypatch.setattr(site_update, "RENDERER_DIGEST", "version 1")
    _session(tmp_path, "one")
    _session(tmp_path, "two")
    assert build.build_site(out_dir=tmp_path / "site") == 0
    return tmp_path


def _session(root, slug, body="first text", project="demo"):
    path = root / "raw/sessions" / f"{slug}.md"
    path.write_text(SESSION.format(slug=slug, body=body, project=project))
    return path


def _content_files(root):
    """Map each session page file and source copy to its last status change."""
    out_dir = root / "site"
    files = [*out_dir.glob("sessions/*/*"), *out_dir.glob("sources/**/*.md")]
    return {str(p.relative_to(out_dir)): p.stat().st_ctime_ns for p in files}


def _rebuild(root):
    before = _content_files(root)
    assert build.build_site(out_dir=root / "site") == 0
    after = _content_files(root)
    return {name for name in after if after[name] != before.get(name)}, before.keys() - after.keys()


def _page_files(slug, project="demo"):
    return {f"sessions/{project}/{slug}{suffix}" for suffix in (".html", ".txt", ".json")}


def test_second_build_writes_no_session_file(site):
    assert _rebuild(site) == (set(), set())


def test_changed_source_updates_only_its_files(site):
    _session(site, "one", "second text")
    assert _rebuild(site) == (_page_files("one") | {"sources/one.md"}, set())
    assert "second text" in (site / "site/sessions/demo/one.html").read_text()


def test_source_with_an_older_time_is_rendered_again(site):
    source = _session(site, "one", "restored text")
    os.utime(source, (1_000_000_000, 1_000_000_000))
    assert _rebuild(site)[0] == _page_files("one") | {"sources/one.md"}


def test_deleted_source_and_leftover_files_go(site):
    (site / "raw/sessions/one.md").unlink()
    (site / "site/old-export.txt").write_text("from an older version")
    assert _rebuild(site) == (set(), _page_files("one") | {"sources/one.md"})
    assert not (site / "site/old-export.txt").exists()
    assert (site / "site/index.html").exists()


def test_empty_project_directory_goes_with_its_last_session(site):
    _session(site, "one", project="other")
    changed, removed = _rebuild(site)
    assert removed == _page_files("one")
    _session(site, "one")
    _rebuild(site)
    assert not (site / "site/sessions/other").exists()
    assert not (site / "site/projects/other.html").exists()


def test_new_package_code_renders_all_pages(site, monkeypatch):
    monkeypatch.setattr(site_update, "RENDERER_DIGEST", "version 2")
    assert _rebuild(site)[0] == _page_files("one") | _page_files("two")
    assert _rebuild(site) == (set(), set())


def test_package_digest_follows_the_code_on_disk(tmp_path):
    (tmp_path / "render.py").write_text("version = 1")
    first = site_update.package_digest(tmp_path)
    (tmp_path / "render.py").write_text("version = 2")
    assert site_update.package_digest(tmp_path) != first


def test_stale_pages_are_gone_before_the_graph_links_to_pages(site, monkeypatch):
    seen = []
    monkeypatch.setattr("llmwiki.graph.copy_to_site", lambda out_dir: seen.extend(out_dir.glob("sessions/*/*.html")))
    (site / "raw/sessions/one.md").unlink()
    _rebuild(site)
    assert [page.name for page in seen] == ["two.html"]


def test_unchanged_build_removes_nothing(site, capsys):
    capsys.readouterr()
    build.build_site(out_dir=site / "site")
    assert "that no source needs" not in capsys.readouterr().out


def test_build_stopped_at_the_graph_keeps_the_old_extras(site, monkeypatch):
    extras = {p for p in (site / "site").rglob("*") if p.is_file()}

    def stop(_out_dir):
        raise KeyboardInterrupt

    monkeypatch.setattr("llmwiki.graph.copy_to_site", stop)
    with pytest.raises(KeyboardInterrupt):
        build.build_site(out_dir=site / "site")
    assert site / "site/manifest.json" in extras
    assert site / "site/docs/index.html" in extras
    assert {p for p in (site / "site").rglob("*") if p.is_file()} == extras


def test_read_only_source_can_change(site):
    source = _session(site, "one", "second text")
    source.chmod(0o444)
    _rebuild(site)
    source.chmod(0o644)
    _session(site, "one", "third text")
    _rebuild(site)
    assert "third text" in (site / "site/sources/one.md").read_text()


def test_source_that_vanishes_during_the_build_stops_nothing(site, monkeypatch):
    real = build.discover_sources

    def vanish_after_read(root):
        found = real(root)
        (site / "raw/sessions/one.md").unlink()
        return found

    monkeypatch.setattr(build, "discover_sources", vanish_after_read)
    _rebuild(site)
    monkeypatch.setattr(build, "discover_sources", real)
    _rebuild(site)
    assert not (site / "site/sessions/demo/one.html").exists()


@pytest.mark.parametrize("suffix", [".html", ".txt", ".json"])
def test_missing_page_file_is_written_again(site, suffix):
    (site / f"site/sessions/demo/one{suffix}").unlink()
    assert _rebuild(site)[0] == _page_files("one")


def _stop_at(monkeypatch, slug):
    real = build.render_session

    def stopping(path, *args):
        if path.stem == slug:
            (args[2] / "sessions/demo" / f"{slug}.html").write_text("half a pa")
            raise KeyboardInterrupt
        return real(path, *args)

    monkeypatch.setattr(build, "render_session", stopping)


def test_stopped_build_keeps_the_site_and_the_next_build_goes_on(site, monkeypatch):
    index = (site / "site/index.html").read_text()
    monkeypatch.setattr(site_update, "RENDERER_DIGEST", "version 2")
    with monkeypatch.context() as stopped:
        _stop_at(stopped, "two")
        with pytest.raises(KeyboardInterrupt):
            build.build_site(out_dir=site / "site")
    assert (site / "site/index.html").read_text() == index
    assert _rebuild(site)[0] == _page_files("two")
    assert "first text" in (site / "site/sessions/demo/two.html").read_text()


def test_failed_sibling_is_written_by_the_next_build(site, monkeypatch):
    _session(site, "one", "second text")

    def fail(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as failing:
        failing.setattr("llmwiki.exporters.write_page_txt", fail)
        _rebuild(site)
    assert _rebuild(site)[0] == _page_files("one")
    assert "second text" in (site / "site/sessions/demo/one.txt").read_text()


def test_source_changed_during_the_build_is_rendered_by_the_next_build(site, monkeypatch):
    real = build.discover_sources
    _session(site, "one", "second text")

    def change_after_read(root):
        found = real(root)
        _session(site, "one", "third text")
        return found

    with monkeypatch.context() as racing:
        racing.setattr(build, "discover_sources", change_after_read)
        _rebuild(site)
    assert _page_files("one") <= _rebuild(site)[0]
    assert "third text" in (site / "site/sessions/demo/one.html").read_text()


def test_two_sources_of_one_page_do_not_rewrite_it_each_build(site):
    nested = site / "raw/sessions/zz/one.md"
    nested.parent.mkdir()
    nested.write_text(SESSION.format(slug="one", body="nested text", project="demo"))
    _rebuild(site)
    assert "nested text" in (site / "site/sessions/demo/one.html").read_text()
    assert _rebuild(site) == (set(), set())


def test_projects_that_differ_in_case_keep_their_pages(site):
    _session(site, "three", project="Demo")
    _rebuild(site)
    assert _rebuild(site) == (set(), set())
    assert (site / "site/sessions/Demo/three.html").exists()


def _generated_files(root):
    out_dir = root / "site"
    files = [*out_dir.glob("projects/*.html"), *out_dir.glob("search-chunks/*.json")]
    return {str(p.relative_to(out_dir)): p.stat().st_mtime_ns for p in files if p.name != "index.html"}


def _set_today(monkeypatch, day):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 4, day, 12, tzinfo=tz)

    monkeypatch.setattr("llmwiki.viz_heatmap.datetime", Clock)
    monkeypatch.setattr(build, "_BUILD_NOW", datetime(2026, 4, day, 12))


def test_next_day_writes_only_the_project_files_with_a_changed_session(site, monkeypatch):
    _session(site, "three", project="other")
    _set_today(monkeypatch, 10)
    _rebuild(site)
    before = _generated_files(site)
    _set_today(monkeypatch, 11)
    _session(site, "three", "second text", project="other")
    _session(site, "four", project="other")
    _rebuild(site)
    after = _generated_files(site)
    assert before.keys() == after.keys()
    assert {name for name in after if after[name] != before[name]} == {
        "projects/other.html", "search-chunks/other.json"}


def test_updated_site_equals_a_full_build(site, monkeypatch):
    _set_today(monkeypatch, 10)
    _session(site, "three", project="other")
    _rebuild(site)
    _set_today(monkeypatch, 20)
    _session(site, "one", "second text")
    (site / "raw/sessions/three.md").unlink()
    _rebuild(site)
    build.build_site(out_dir=site / "full/site")
    updated, full = ({p.relative_to(root): p.read_bytes() for p in root.rglob("*")
                      if p.is_file() and p.name not in {"manifest.json", "rss.xml"}} for root in (site / "site", site / "full/site"))
    assert updated == full


WRONG_DAYS = pytest.mark.parametrize("wrong_day", ["0001-01-01", "2999-01-01", "9999-12-31"])


@WRONG_DAYS
def test_wrong_session_date_does_not_move_the_project_heatmap(site, wrong_day):
    session = _session(site, "three")
    session.write_text(session.read_text().replace("2026-04-09", wrong_day))
    _rebuild(site)
    days = re.findall(r"demo activity (\S+) —", (site / "site/projects/demo.html").read_text())
    assert days[-1] == "2026-04-09"


@WRONG_DAYS
def test_project_without_a_valid_date_has_no_heatmap(site, wrong_day):
    session = _session(site, "three", project="other")
    session.write_text(session.read_text().replace("2026-04-09", wrong_day))
    _rebuild(site)
    assert "heatmap-section" not in (site / "site/projects/other.html").read_text()


def test_session_page_has_no_freshness_badge(site):
    assert 'class="freshness' not in (site / "site/sessions/demo/one.html").read_text()
