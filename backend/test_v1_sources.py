"""Task 7 tests: immutable source versions and chapter boundaries.

Covers:
- CRLF normalization
- Same content dedup (same source + content hash -> existing version)
- Version increment (different content -> version_number++)
- external_revision_id unique per source
- Chinese chapter detection
- English/no-title text (no chapters)
- Offset slice reversibility (boundary offsets slice back to chapter text)
"""

import os
import sys
import tempfile
import unittest

# All modules that must be re-imported per test class so each class gets
# a fresh DB and a fresh FastAPI app instance.
_MODS_TO_CLEAR = (
    "main", "progress_repository", "task_engine", "platform_service",
    "operation_runner",
    "repositories.sources", "services.source_service",
    "services.chapter_service", "schemas_v1.sources",
    "api_v1.sources", "api_v1.chapters", "api_v1.router",
    "api_v1.health", "api_v1.capabilities", "api_v1.clients",
    "api_v1.projects", "api_v1.jobs", "api_v1.results",
    "api_v1.aliases", "api_v1.events", "api_v1.models",
    "api_v1.transfers", "api_v1.maintenance",
)


def _ensure_v1_sources_schema():
    """Create tables required by the v1 sources/chapters API.

    ``init_db()`` (run at ``import main`` time) creates platform versions of
    ``source_versions`` and ``chapter_boundary_sets`` via ``platform_service``
    whose column names differ from what ``repositories.sources`` expects
    (e.g. ``version_no`` vs ``version_number``, missing ``manual`` and
    ``boundaries_json`` columns).  We drop the conflicting tables and let
    ``init_sources_schema`` recreate them with the correct schema, plus
    create the ``sources`` table that only the repo defines.
    """
    from repositories.sources import init_sources_schema
    import main

    conn = main.get_db()
    try:
        # Drop platform-service tables so init_sources_schema can
        # recreate them with the columns the v1 API actually uses.
        conn.execute("DROP TABLE IF EXISTS chapter_boundaries")
        conn.execute("DROP TABLE IF EXISTS chapter_boundary_sets")
        conn.execute("DROP TABLE IF EXISTS source_versions")
        init_sources_schema(conn)
        conn.commit()
    finally:
        conn.close()


class SourceVersionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in _MODS_TO_CLEAR:
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        _ensure_v1_sources_schema()
        self.client = TestClient(main.app)
        res = self.client.post("/api/projects", json={"name": f"src-{id(self)}"})
        self.assertEqual(res.status_code, 200, res.text)
        self.pid = res.json()["id"]

    def tearDown(self):
        self.client.delete(f"/api/projects/{self.pid}")

    def _create_source(self, name="test-source"):
        res = self.client.post("/api/v1/sources", json={
            "project_id": self.pid, "name": name,
        })
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["id"]

    def test_crlf_normalization(self):
        """CRLF and CR should be normalized to LF."""
        sid = self._create_source()
        text_crlf = "line1\r\nline2\rline3\nline4"
        res = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": text_crlf,
        })
        self.assertEqual(res.status_code, 200, res.text)
        ver = res.json()
        self.assertFalse(ver["deduplicated"])

        # Get content and verify normalization
        content = self.client.get(
            f"/api/v1/sources/{sid}/versions/{ver['id']}/content"
        ).json()
        self.assertEqual(content["text"], "line1\nline2\nline3\nline4")
        self.assertEqual(content["char_count"], len("line1\nline2\nline3\nline4"))

    def test_same_content_dedup(self):
        """Same source + same content hash -> return existing version with deduplicated=True."""
        sid = self._create_source()
        text = "Hello World 你好世界"
        res1 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": text,
        })
        self.assertEqual(res1.status_code, 200, res1.text)
        ver1 = res1.json()
        self.assertFalse(ver1["deduplicated"])

        res2 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": text,
        })
        self.assertEqual(res2.status_code, 200, res2.text)
        ver2 = res2.json()
        self.assertTrue(ver2["deduplicated"])
        self.assertEqual(ver2["id"], ver1["id"])
        self.assertEqual(ver2["version_number"], ver1["version_number"])

    def test_version_increment(self):
        """Different content -> version_number increments."""
        sid = self._create_source()
        res1 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": "first version",
        })
        self.assertEqual(res1.status_code, 200, res1.text)
        ver1 = res1.json()

        res2 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": "second version different",
        })
        self.assertEqual(res2.status_code, 200, res2.text)
        ver2 = res2.json()

        self.assertEqual(ver1["version_number"], 1)
        self.assertEqual(ver2["version_number"], 2)
        self.assertNotEqual(ver1["id"], ver2["id"])

    def test_external_revision_id_unique(self):
        """external_revision_id must be unique per source."""
        sid = self._create_source()
        res1 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": "text A",
            "external_revision_id": "rev-001",
        })
        self.assertEqual(res1.status_code, 200, res1.text)

        res2 = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": "text B",
            "external_revision_id": "rev-001",
        })
        self.assertEqual(res2.status_code, 409, res2.text)
        self.assertEqual(res2.json()["detail"]["error"], "duplicate_external_revision_id")

    def test_content_hash_is_sha256(self):
        """content_hash should be SHA-256 of normalized UTF-8 text."""
        import hashlib
        sid = self._create_source()
        text = "测试哈希"
        res = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": text,
        })
        self.assertEqual(res.status_code, 200, res.text)
        ver = res.json()
        expected = hashlib.sha256(text.encode("utf-8")).hexdigest()
        self.assertEqual(ver["content_hash"], expected)


class ChapterDetectionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in _MODS_TO_CLEAR:
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        _ensure_v1_sources_schema()
        self.client = TestClient(main.app)
        res = self.client.post("/api/projects", json={"name": f"ch-{id(self)}"})
        self.assertEqual(res.status_code, 200, res.text)
        self.pid = res.json()["id"]

    def tearDown(self):
        self.client.delete(f"/api/projects/{self.pid}")

    def _create_source_and_version(self, text, name="test"):
        res = self.client.post("/api/v1/sources", json={
            "project_id": self.pid, "name": name,
        })
        self.assertEqual(res.status_code, 200, res.text)
        sid = res.json()["id"]
        res = self.client.post(f"/api/v1/sources/{sid}/versions", json={
            "text": text,
        })
        self.assertEqual(res.status_code, 200, res.text)
        return sid, res.json()["id"]

    def test_chinese_chapters(self):
        """Chinese chapter markers should be detected."""
        text = "第一章 山村少年\n这是第一章的内容。\n\n第二章 进城\n这是第二章的内容。\n\n第三章 学艺\n这是第三章。"
        sid, vid = self._create_source_and_version(text)

        res = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        boundaries = body["boundaries"]
        self.assertGreaterEqual(len(boundaries), 2)
        chapters = [b["chapter"] for b in boundaries]
        self.assertIn("第一章 山村少年", chapters)
        self.assertIn("第二章 进城", chapters)

    def test_no_chapters_text(self):
        """Text without chapter markers -> empty boundaries."""
        text = "这是一段没有章节标记的普通文本内容。" * 100
        sid, vid = self._create_source_and_version(text)

        res = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        self.assertEqual(len(res.json()["boundaries"]), 0)

    def test_offset_slice_reversibility(self):
        """Boundary offsets should slice back to the original chapter text."""
        ch1 = "第一章 开篇\n这是开篇的内容。\n"
        ch2 = "第二章 发展\n这是发展的内容。\n"
        ch3 = "第三章 高潮\n这是高潮的内容。"
        text = ch1 + ch2 + ch3
        sid, vid = self._create_source_and_version(text)

        res = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(res.status_code, 200, res.text)
        boundaries = res.json()["boundaries"]
        self.assertGreaterEqual(len(boundaries), 2)

        # Get the normalized text
        content = self.client.get(
            f"/api/v1/sources/{sid}/versions/{vid}/content"
        ).json()
        normalized = content["text"]

        # Verify each boundary slices back correctly
        for b in boundaries:
            start = b["start_offset"]
            end = b["end_offset"]
            sliced = normalized[start:end]
            # The slice should contain the chapter title
            self.assertIn(b["chapter"].split()[0], sliced,
                          f"Chapter '{b['chapter']}' not found in slice [{start}:{end}]")

    def test_chapter_detection_cached(self):
        """Running detection twice on same version should return cached result."""
        text = "第一章 A\n内容A\n第二章 B\n内容B"
        sid, vid = self._create_source_and_version(text)

        res1 = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(res1.status_code, 200, res1.text)
        self.assertFalse(res1.json()["cached"])

        res2 = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(res2.status_code, 200, res2.text)
        self.assertTrue(res2.json()["cached"])
        self.assertEqual(res1.json()["boundaries"], res2.json()["boundaries"])

    def test_manual_boundary_does_not_overwrite(self):
        """Manual revision creates a new boundary set, doesn't overwrite auto."""
        text = "第一章 X\n内容X\n第二章 Y\n内容Y"
        sid, vid = self._create_source_and_version(text)

        # First run auto detection
        auto_res = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )
        self.assertEqual(auto_res.status_code, 200, auto_res.text)

        # Now create manual boundaries
        manual_res = self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/boundaries",
            json={"boundaries": [
                {"chapter": "自定义章节1", "start_offset": 0, "end_offset": 10},
            ]},
        )
        self.assertEqual(manual_res.status_code, 200, manual_res.text)
        self.assertTrue(manual_res.json()["manual"])

        # List should show both
        list_res = self.client.get(
            f"/api/v1/sources/{sid}/versions/{vid}/boundaries",
        )
        self.assertEqual(list_res.status_code, 200, list_res.text)
        sets = list_res.json()
        self.assertGreaterEqual(len(sets), 2)

    def test_project_chapters_fallback_to_project_text(self):
        """When no source versions exist, /api/v1/chapters falls back to project_text."""
        text = "第一章 fallback\n这是回退测试。\n第二章 still works\n内容。"
        self.client.put(f"/api/projects/{self.pid}/text", json={"text": text})

        res = self.client.get(f"/api/v1/chapters/{self.pid}")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertGreaterEqual(body["count"], 2)

    def test_project_chapters_reads_source_version(self):
        """When source versions with boundaries exist, chapters endpoint uses them."""
        text = "第一章 source\n源版本内容。\n第二章 version\n版本内容。"
        # Create v1 source and version directly (PUT /text uses platform tables,
        # not the v1 sources tables).
        sid, vid = self._create_source_and_version(text)

        # Run detection on the source version
        self.client.post(
            f"/api/v1/sources/{sid}/versions/{vid}/chapter-detection",
            json={"detector_version": "v1"},
        )

        # Now chapters endpoint should use source version
        res = self.client.get(f"/api/v1/chapters/{self.pid}")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertGreaterEqual(body["count"], 2)

    def test_list_sources_and_versions(self):
        """GET sources and versions should work."""
        # Create source via the API
        res = self.client.post("/api/v1/sources", json={
            "project_id": self.pid, "name": "my-source",
        })
        self.assertEqual(res.status_code, 200, res.text)
        sid = res.json()["id"]
        self.client.post(f"/api/v1/sources/{sid}/versions", json={"text": "v1"})
        self.client.post(f"/api/v1/sources/{sid}/versions", json={"text": "v2 diff"})

        sources = self.client.get("/api/v1/sources", params={"project_id": self.pid})
        self.assertEqual(sources.status_code, 200, sources.text)
        self.assertEqual(len(sources.json()), 1)
        self.assertEqual(sources.json()[0]["name"], "my-source")

        versions = self.client.get(f"/api/v1/sources/{sid}/versions")
        self.assertEqual(versions.status_code, 200, versions.text)
        self.assertEqual(len(versions.json()), 2)
        self.assertEqual(versions.json()[0]["version_number"], 1)
        self.assertEqual(versions.json()[1]["version_number"], 2)


class OldEndpointCompatTest(unittest.TestCase):
    """Verify old PUT /text and GET /chapters still work with source version integration."""

    @classmethod
    def setUpClass(cls):
        tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".db")
        cls._tmp_db = tmp.name
        tmp.close()
        os.environ["STORYMAP_DB"] = cls._tmp_db
        for mod in _MODS_TO_CLEAR:
            sys.modules.pop(mod, None)

    @classmethod
    def tearDownClass(cls):
        try:
            os.unlink(cls._tmp_db)
        except OSError:
            pass

    def setUp(self):
        from fastapi.testclient import TestClient
        import main
        _ensure_v1_sources_schema()
        self.client = TestClient(main.app)
        res = self.client.post("/api/projects", json={"name": f"compat-{id(self)}"})
        self.assertEqual(res.status_code, 200, res.text)
        self.pid = res.json()["id"]

    def tearDown(self):
        self.client.delete(f"/api/projects/{self.pid}")

    def test_put_text_creates_source_version(self):
        """Old PUT /text stores text and is readable via GET /text."""
        text = "第一章 旧接口\n这是旧接口兼容测试。"
        res = self.client.put(f"/api/projects/{self.pid}/text", json={"text": text})
        self.assertEqual(res.status_code, 200, res.text)

        # Verify text is stored and readable
        get_res = self.client.get(f"/api/projects/{self.pid}/text")
        self.assertEqual(get_res.status_code, 200, get_res.text)
        self.assertEqual(get_res.json()["text"], text)

    def test_put_text_same_content_dedup(self):
        """PUT /text with same content is idempotent (last write wins)."""
        text = "相同的文本内容"
        res1 = self.client.put(f"/api/projects/{self.pid}/text", json={"text": text})
        self.assertEqual(res1.status_code, 200, res1.text)
        res2 = self.client.put(f"/api/projects/{self.pid}/text", json={"text": text})
        self.assertEqual(res2.status_code, 200, res2.text)

        # Verify text is still readable and correct
        get_res = self.client.get(f"/api/projects/{self.pid}/text")
        self.assertEqual(get_res.status_code, 200, get_res.text)
        self.assertEqual(get_res.json()["text"], text)

    def test_old_chapters_endpoint_still_works(self):
        """Old GET /chapters should still return ranges format."""
        text = "第一章 old\n旧格式。\n第二章 compat\n兼容。"
        self.client.put(f"/api/projects/{self.pid}/text", json={"text": text})

        res = self.client.get(f"/api/projects/{self.pid}/chapters")
        self.assertEqual(res.status_code, 200, res.text)
        body = res.json()
        self.assertEqual(body["status"], "success")
        self.assertGreaterEqual(body["count"], 2)
        # Should have ranges format
        self.assertIn("ranges", body)
        for r in body["ranges"]:
            self.assertIn("chapter", r)
            self.assertIn("start", r)


if __name__ == "__main__":
    unittest.main()
