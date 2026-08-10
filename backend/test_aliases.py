"""Regression tests for 异名同人合并（node_aliases + /data 视图变换）。"""

import os
import sqlite3
import tempfile
import unittest

from test_project_description import _bootstrap_app, _import_main_with_db


def _seed_graph(conn, pid):
    """写入一个三节点小图：韩立(hanli)、韩老魔(laomo)、墨彩环(mocai)、韩跑跑(paopao)。"""
    conn.executemany(
        "INSERT INTO nodes (id, label, sect, project_id) VALUES (?, ?, '', ?)",
        [
            ("hanli", "韩立", pid),
            ("laomo", "韩老魔", pid),
            ("mocai", "墨彩环", pid),
            ("paopao", "韩跑跑", pid),
            ("other", "厉飞雨", pid),
        ],
    )
    conn.executemany(
        "INSERT INTO edges (id, source, target, label, occurrence, project_id) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("e_hl_mc", "hanli", "mocai", "道侣", 1, pid),
            ("e_lm_mc", "laomo", "mocai", "道侣", 2, pid),
            ("e_lm_ot", "laomo", "other", "仇敌", 1, pid),
        ],
    )
    conn.commit()


class AliasApiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.NamedTemporaryFile(prefix="storymap_alias_", suffix=".db", delete=False)
        self.tmp.close()
        self.main = _import_main_with_db(self.tmp.name)
        self.main.init_db()
        self.client = _bootstrap_app(self.main)
        conn = sqlite3.connect(self.tmp.name)
        try:
            conn.execute("INSERT INTO projects (id, name) VALUES (?, ?)", ("p1", "凡人"))
            _seed_graph(conn, "p1")
        finally:
            conn.close()

    def tearDown(self):
        self.client.close()
        for suffix in ("", "-wal", "-shm"):
            try:
                os.unlink(self.tmp.name + suffix)
            except FileNotFoundError:
                pass

    def _add(self, alias, main, pid="p1"):
        return self.client.post(f"/api/projects/{pid}/aliases",
                                json={"alias_label": alias, "main_label": main})

    # ---------- CRUD ----------

    def test_list_aliases_empty_then_after_add(self):
        res = self.client.get("/api/projects/p1/aliases")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["aliases"], [])

        r = self._add("韩老魔", "韩立")
        self.assertEqual(r.status_code, 200)
        alias_id = r.json()["id"]

        res = self.client.get("/api/projects/p1/aliases")
        rows = res.json()["aliases"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], alias_id)
        self.assertEqual(rows[0]["alias_label"], "韩老魔")
        self.assertEqual(rows[0]["main_label"], "韩立")

    def test_delete_alias(self):
        alias_id = self._add("韩老魔", "韩立").json()["id"]
        r = self.client.delete(f"/api/projects/p1/aliases/{alias_id}")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.client.get("/api/projects/p1/aliases").json()["aliases"], [])
        r404 = self.client.delete(f"/api/projects/p1/aliases/{alias_id}")
        self.assertEqual(r404.status_code, 404)

    # ---------- 校验 ----------

    def test_validation(self):
        self.assertEqual(self._add("  ", "韩立").status_code, 422)
        self.assertEqual(self._add("韩老魔", "").status_code, 422)
        self.assertEqual(self._add("韩老魔", "韩老魔").status_code, 422)
        self.assertEqual(self._add("不存在", "韩立").status_code, 422)
        self.assertEqual(self._add("韩老魔", "不存在").status_code, 422)

    def test_duplicate_alias_rejected(self):
        self.assertEqual(self._add("韩老魔", "韩立").status_code, 200)
        self.assertEqual(self._add("韩老魔", "韩立").status_code, 409)

    def test_cycle_rejected(self):
        self.assertEqual(self._add("韩老魔", "韩立").status_code, 200)
        # 韩立 → 韩老魔 会成环
        self.assertEqual(self._add("韩立", "韩老魔").status_code, 422)

    def test_chain_resolution_allowed(self):
        self.assertEqual(self._add("韩老魔", "韩立").status_code, 200)
        # 韩跑跑 → 韩老魔（韩老魔 本身是别名）允许，解析根为 韩立
        self.assertEqual(self._add("韩跑跑", "韩老魔").status_code, 200)
        # 重复别名 409；韩老魔 已是别名
        self.assertEqual(self._add("韩老魔", "韩跑跑").status_code, 409)

    def test_chain_cycle_rejected_when_alias_not_yet_mapped(self):
        # 韩跑跑 → 韩老魔 已存在；再建 韩老魔 → 韩跑跑 会在链上成环 → 422
        self.assertEqual(self._add("韩跑跑", "韩老魔").status_code, 200)
        self.assertEqual(self._add("韩老魔", "韩跑跑").status_code, 422)

    # ---------- /data 视图变换 ----------

    def _data(self, pid="p1"):
        return self.client.get(f"/api/projects/{pid}/data").json()

    def _node_by_label(self, data, label):
        return next(n for n in data["nodes"] if n["label"] == label)

    def _edges_between(self, data, src_label, tgt_label):
        ids = {n["id"]: n["label"] for n in data["nodes"]}
        out = []
        for e in data["edges"]:
            if ids.get(e["source"]) == src_label and ids.get(e["target"]) == tgt_label:
                out.append(e)
        return out

    def test_data_alias_of_marking(self):
        self._add("韩老魔", "韩立")
        data = self._data()
        self.assertEqual(self._node_by_label(data, "韩老魔")["alias_of"], "hanli")
        self.assertNotIn("alias_of", self._node_by_label(data, "韩立"))
        self.assertNotIn("alias_of", self._node_by_label(data, "墨彩环"))

    def test_data_conflict_edge_merged(self):
        self._add("韩老魔", "韩立")
        data = self._data()
        edges = self._edges_between(data, "韩立", "墨彩环")
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["label"], "道侣（韩老魔）")
        self.assertEqual(edges[0]["occurrence"], 3)
        # 别名独占边不迁移、无后缀
        lonely = self._edges_between(data, "韩老魔", "厉飞雨")
        self.assertEqual(len(lonely), 1)
        self.assertEqual(lonely[0]["label"], "仇敌")
        self.assertEqual(lonely[0]["occurrence"], 1)

    def test_data_chain_resolution(self):
        self._add("韩老魔", "韩立")
        self._add("韩跑跑", "韩老魔")
        data = self._data()
        self.assertEqual(self._node_by_label(data, "韩跑跑")["alias_of"], "hanli")
        # 韩跑跑没有连墨彩环的边；只有 韩老魔 的边合并进 韩立
        edges = self._edges_between(data, "韩立", "墨彩环")
        self.assertEqual(len(edges), 1)
        self.assertEqual(edges[0]["label"], "道侣（韩老魔）")
        self.assertEqual(edges[0]["occurrence"], 3)

    def test_delete_restores_data(self):
        alias_id = self._add("韩老魔", "韩立").json()["id"]
        self.assertIn("alias_of", self._node_by_label(self._data(), "韩老魔"))
        self.client.delete(f"/api/projects/p1/aliases/{alias_id}")
        data = self._data()
        self.assertNotIn("alias_of", self._node_by_label(data, "韩老魔"))
        self.assertEqual(len(self._edges_between(data, "韩立", "墨彩环")), 1)
        self.assertEqual(self._edges_between(data, "韩立", "墨彩环")[0]["label"], "道侣")

    def test_data_returns_aliases_field(self):
        self._add("韩老魔", "韩立")
        aliases = self._data()["aliases"]
        self.assertEqual(len(aliases), 1)
        self.assertEqual(aliases[0]["alias_label"], "韩老魔")


class AliasSchemaMigrationTest(unittest.TestCase):
    def test_init_db_creates_node_aliases_on_legacy_db(self):
        fd, path = tempfile.mkstemp(prefix="storymap_alias_mig_", suffix=".db")
        os.close(fd)
        try:
            conn = sqlite3.connect(path)
            conn.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT)")
            conn.execute("CREATE TABLE nodes (id TEXT, label TEXT, sect TEXT, chapter TEXT DEFAULT '', project_id TEXT NOT NULL, PRIMARY KEY(id, project_id))")
            conn.execute("CREATE TABLE edges (id TEXT PRIMARY KEY, source TEXT, target TEXT, label TEXT, chapter TEXT DEFAULT '', occurrence INTEGER NOT NULL DEFAULT 1, project_id TEXT NOT NULL, stage TEXT DEFAULT '', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)")
            conn.commit()
            conn.close()
            main = _import_main_with_db(path)
            main.init_db()
            conn = sqlite3.connect(path)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(node_aliases)").fetchall()}
            finally:
                conn.close()
            self.assertTrue({"id", "project_id", "alias_label", "main_label", "created_at"} <= cols)
        finally:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    unittest.main()