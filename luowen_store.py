# -*- coding: utf-8 -*-
"""luowen_store.py —— 测量结果落盘层：SQLite(WAL) + outbox。

为什么不用 Excel 当数据库（对应调研建议 P0）：
  * 写放大 O(n)：load_workbook + save 全量重写，3 万行实测 5.9s/次，
    且完全占据主循环 → UDP 接收缓冲堆满 → 内核丢包不通知应用。
  * 无事务：openpyxl.save 中途失败会留下半截文件。
  * 无并发：文件被 Excel 打开时 save 抛 PermissionError（现场极常见）。
  * 无索引、无 SQL、行数上限 1,048,576。

本模块的设计要点：
  1. **先落库再发 UDP**（outbox 模式）：acked=0 → 发送 → 收 ACK 后 acked=1。
     进程重启后扫描 acked=0 补发，数据不丢且不重复计数。
  2. **WAL 模式**：读写不互斥；`synchronous=NORMAL` 兼顾安全与速度。
  3. **UNIQUE(seq, station)** + INSERT OR IGNORE：天然幂等，重复帧不产生重复行。
  4. **每次操作使用短连接**：现场是低频单机，连接开销远小于可靠性收益；
     避免长期持有的连接在异常后变成"半死"状态。

⚠️ WAL 不能放在网络共享盘（SQLite 官方要求所有进程能访问同机共享内存）。
   `D:\\lW_JianCe` 必须是本地盘。
"""

from __future__ import division

import json
import os
import sqlite3
import time
from datetime import datetime

DEFAULT_DB = "D:\\lW_JianCe\\data_luowen\\measurement.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS measurement(
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_utc       TEXT    NOT NULL,
    seq          INTEGER,                 -- NULL = 无序号（v1 帧），不参与唯一约束
    station      TEXT    NOT NULL DEFAULT '',
    part_no      TEXT,
    result       TEXT    NOT NULL,
    values_json  TEXT,
    image_path   TEXT,
    acked        INTEGER NOT NULL DEFAULT 0,
    retry_count  INTEGER NOT NULL DEFAULT 0,
    last_error   TEXT,
    run_id       TEXT,                    -- 操作界面的测算编号（历史页回看用）
    UNIQUE(seq, station)
);
CREATE INDEX IF NOT EXISTS idx_measurement_ts   ON measurement(ts_utc);
CREATE INDEX IF NOT EXISTS idx_measurement_ack  ON measurement(acked);
CREATE INDEX IF NOT EXISTS idx_measurement_run  ON measurement(run_id);
CREATE TABLE IF NOT EXISTS meta(
    k TEXT PRIMARY KEY,
    v TEXT
);
"""


def _now_utc():
    """UTC ISO8601（带 Z，毫秒精度）。现场显示时再转本地时区。

    用 time.gmtime 而非 datetime.utcnow()：后者在新版 Python 上已弃用，
    而本项目要同时跑 3.6（现场）与 3.12（开发机），不能靠版本分支。
    """
    t = time.time()
    g = time.gmtime(t)
    ms = int((t - int(t)) * 1000)
    return "%04d-%02d-%02dT%02d:%02d:%02d.%03dZ" % (
        g.tm_year, g.tm_mon, g.tm_mday, g.tm_hour, g.tm_min, g.tm_sec, ms)


class MeasurementStore(object):
    """测量结果存储。所有公开方法**不抛异常**，失败返回 False/None 并记 last_error。"""

    def __init__(self, db_path=DEFAULT_DB, timeout_s=5.0):
        self.db_path = db_path
        self.timeout_s = timeout_s
        self.last_error = None
        self._ready = False

    # ------------------------------------------------------------ 连接
    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=self.timeout_s)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=%d" % int(self.timeout_s * 1000))
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def init(self):
        """建目录、建表、设 WAL。返回 True 表示可用。"""
        try:
            d = os.path.dirname(self.db_path)
            if d and not os.path.isdir(d):
                os.makedirs(d)
            conn = self._connect()
            try:
                conn.executescript(SCHEMA)
                self._migrate(conn)
                conn.commit()
            finally:
                conn.close()
            self._ready = True
            self.last_error = None
            return True
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            self._ready = False
            return False

    def is_ready(self):
        return self._ready

    def _migrate(self, conn):
        """老库补列：现场已有的 measurement.db 是旧 schema，不能重建（会丢数据）。

        `run_id` 是操作界面「④ 测量历史」回看图片用的测算编号，旧库没有这一列。
        只在缺列时 ALTER TABLE ADD COLUMN（SQLite 允许存量大表瞬间加列），
        加完补一条索引。任何异常都吞掉 —— 迁移失败不能让 init() 变失败，
        否则整个历史功能会因为一条 ALTER 而全灭；查询侧对缺列另有兜底。
        """
        try:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(measurement)")]
            if "run_id" not in cols:
                conn.execute("ALTER TABLE measurement ADD COLUMN run_id TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_measurement_run"
                         " ON measurement(run_id)")
        except Exception as e:
            self.migrate_error = "%s: %s" % (e.__class__.__name__, e)

    # ------------------------------------------------------------ 写
    def record(self, result, values=None, seq=0, station="",
               part_no=None, image_path=None, acked=0, run_id=None):
        """插入一条测量记录。返回 rowid；重复 (seq,station) 返回已有 rowid。

        **先落库再发 UDP** 的第一步：此处 acked 默认 0。

        ## 关于 seq=0 的坑（实测发现）

        v1 旧协议没有序号，`seq` 恒为 0。而表上有 `UNIQUE(seq, station)`，
        于是**同一台设备的所有 v1 记录都会撞成一行**：回环测试里连测 3 次
        只落库 1 条。修法是 seq<=0 时不参与唯一约束 —— 用 NULL 而不是 0
        写入（SQLite 的 UNIQUE 允许多个 NULL），同时把序号补进 values 里
        留作追溯。

        `run_id`：操作界面的测算编号（可选）。历史页靠它去内存里找图形数据，
        所以写 values 时也会补一份到 `values["run_id"]`，这样即使这个库是很旧的
        版本、ALTER 加列失败，历史条目仍然能拿到 run_id。
        """
        try:
            if not self._ready and not self.init():
                return None
            if run_id and isinstance(values, dict) and "run_id" not in values:
                values = dict(values)
                values["run_id"] = str(run_id)
            payload = json.dumps(values, ensure_ascii=False) if values is not None else None
            seq_val = int(seq or 0)
            # seq<=0 → 写入 NULL，让 UNIQUE(seq,station) 不合并无序号记录
            seq_db = seq_val if seq_val > 0 else None
            conn = self._connect()
            try:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO measurement"
                    "(ts_utc, seq, station, part_no, result, values_json, image_path,"
                    " acked, run_id) VALUES(?,?,?,?,?,?,?,?,?)",
                    (_now_utc(), seq_db, station or "", part_no,
                     str(result), payload, image_path, int(acked),
                     str(run_id) if run_id else None))
                conn.commit()
                if cur.rowcount > 0:
                    return cur.lastrowid
                # 重复：返回已存在的 id
                if seq_db is None:
                    return None
                row = conn.execute(
                    "SELECT id FROM measurement WHERE seq=? AND station=?",
                    (seq_db, station or "")).fetchone()
                return row[0] if row else None
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return None

    def mark_acked(self, rowid):
        """收到对端 RESULT_ACK 后置 acked=1。幂等。"""
        try:
            if rowid is None:
                return False
            conn = self._connect()
            try:
                conn.execute("UPDATE measurement SET acked=1, last_error=NULL WHERE id=?",
                             (int(rowid),))
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return False

    def bump_retry(self, rowid, error=None):
        """补发失败时累加重试次数并记录原因。"""
        try:
            if rowid is None:
                return False
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE measurement SET retry_count=retry_count+1, last_error=? WHERE id=?",
                    (error, int(rowid)))
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return False

    # ------------------------------------------------------------ 读
    def pending(self, limit=100):
        """待补发记录（acked=0），按 id 升序。返回 list[dict]。"""
        try:
            if not self._ready and not self.init():
                return []
            conn = self._connect()
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT id, ts_utc, seq, station, result, values_json,"
                    " image_path, retry_count, last_error"
                    " FROM measurement WHERE acked=0 ORDER BY id ASC LIMIT ?",
                    (int(limit),)).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return []

    def count(self, acked=None):
        try:
            if not self._ready and not self.init():
                return None
            conn = self._connect()
            try:
                if acked is None:
                    row = conn.execute("SELECT COUNT(*) FROM measurement").fetchone()
                else:
                    row = conn.execute("SELECT COUNT(*) FROM measurement WHERE acked=?",
                                       (int(acked),)).fetchone()
                return row[0] if row else None
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return None

    def recent(self, limit=20):
        try:
            if not self._ready and not self.init():
                return []
            conn = self._connect()
            try:
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT * FROM measurement ORDER BY id DESC LIMIT ?",
                    (int(limit),)).fetchall()
                out = []
                for r in rows:
                    d = dict(r)
                    # values_json 反序列化成 values，方便调用方直接用
                    raw = d.pop("values_json", None)
                    if raw:
                        try:
                            d["values"] = json.loads(raw)
                        except Exception:
                            d["values"] = None
                            d["values_raw"] = raw
                    else:
                        d["values"] = None
                    out.append(d)
                return out
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return []

    # ------------------------------------------------------------ 历史查询
    def _decode_row(self, row):
        """sqlite3.Row/元组 -> dict，并把 values_json 反序列化成 values。"""
        d = dict(row)
        raw = d.pop("values_json", None)
        if d.get("run_id"):
            d["run_id"] = str(d["run_id"])
        if raw:
            try:
                d["values"] = json.loads(raw)
            except Exception:
                d["values"] = None
                d["values_raw"] = raw
        else:
            d["values"] = None
        # 老版本没有 run_id 列时，退而取 values 里带的那份
        if not d.get("run_id") and isinstance(d.get("values"), dict):
            rid = d["values"].get("run_id")
            if rid:
                d["run_id"] = str(rid)
        return d

    @staticmethod
    def _history_where(result=None, since=None, until=None, q=None):
        """拼 WHERE 子句 -> (sql_text, params_list)。

        * ``result``: 'ok' / 'ng' / None(全部)；以 result 列的 'OK' 为准，
          其余任何取值（含旧的 'MEASURE FAILED'）都算不合格。
        * ``since`` / ``until``: **UTC ISO8601** 字符串，与 ts_utc 同格式，
          因此可以直接用字符串比较（格式定长，字典序 = 时间序）。
        * ``q``: 关键字，对 values_json / part_no / station / run_id / result
          做不区分大小写的子串匹配（LIKE，通配符已转义）。
        """
        where, params = [], []
        if result == "ok":
            where.append("result = ?")
            params.append("OK")
        elif result == "ng":
            where.append("(result IS NULL OR result <> ?)")
            params.append("OK")
        if since:
            where.append("ts_utc >= ?")
            params.append(since)
        if until:
            where.append("ts_utc <= ?")
            params.append(until)
        if q:
            kw = "%" + str(q).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(IFNULL(values_json,'') LIKE ? ESCAPE '\\'"
                         " OR IFNULL(part_no,'') LIKE ? ESCAPE '\\'"
                         " OR IFNULL(station,'') LIKE ? ESCAPE '\\'"
                         " OR IFNULL(run_id,'') LIKE ? ESCAPE '\\'"
                         " OR IFNULL(result,'') LIKE ? ESCAPE '\\')")
            params.extend([kw] * 5)
        sql = (" WHERE " + " AND ".join(where)) if where else ""
        return sql, params

    def history(self, page=1, limit=50, result=None, since=None, until=None, q=None):
        """分页查历史。返回 dict；**永不抛异常**，失败时带 ok=False + 中文 err。

        ``stats`` 是**全表**的合格/不合格计数（不受筛选影响），供列表页显眼展示。
        """
        out = {"ok": False, "err": None, "items": [], "total": 0,
               "page": int(page or 1), "limit": int(limit or 50), "pages": 1,
               "stats": {"ok": 0, "ng": 0}}
        try:
            page = max(1, int(page or 1))
            limit = max(1, min(500, int(limit or 50)))
            out["page"], out["limit"] = page, limit
            if not self._ready and not self.init():
                out["err"] = "历史库不可用：%s" % (self.last_error or "初始化失败")
                return out
            where_sql, params = self._history_where(result, since, until, q)
            conn = self._connect()
            try:
                conn.row_factory = sqlite3.Row
                total = conn.execute(
                    "SELECT COUNT(*) FROM measurement" + where_sql, params).fetchone()[0]
                rows = conn.execute(
                    "SELECT * FROM measurement" + where_sql
                    + " ORDER BY id DESC LIMIT ? OFFSET ?",
                    params + [limit, (page - 1) * limit]).fetchall()
                out["items"] = [self._decode_row(r) for r in rows]
                out["total"] = int(total)
                out["pages"] = int((total + limit - 1) // limit) if total else 1
                try:
                    ok_n = conn.execute(
                        "SELECT COUNT(*) FROM measurement WHERE result = ?",
                        ("OK",)).fetchone()[0]
                    all_n = conn.execute(
                        "SELECT COUNT(*) FROM measurement").fetchone()[0]
                    out["stats"] = {"ok": int(ok_n),
                                    "ng": int(all_n) - int(ok_n)}
                except Exception:
                    pass
                out["ok"] = True
                return out
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            out["err"] = "查询历史失败：%s" % (self.last_error,)
            return out

    def get(self, row_id):
        """按 id 取单条。返回 dict 或 None。"""
        try:
            if not self._ready and not self.init():
                return None
            conn = self._connect()
            try:
                conn.row_factory = sqlite3.Row
                row = conn.execute("SELECT * FROM measurement WHERE id = ?",
                                   (int(row_id),)).fetchone()
                return self._decode_row(row) if row else None
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return None

    def purge_before(self, cutoff_utc):
        """删掉 ts_utc < cutoff_utc 的行，返回删除条数；失败返回 None。

        cutoff_utc 必须是 **UTC ISO8601**（与 ts_utc 同格式）。
        被保留策略调用，**不做 VACUUM**（现场库可能正被读，VACUUM 要整库锁）。
        """
        try:
            if not self._ready and not self.init():
                return None
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM measurement WHERE ts_utc < ?",
                                   (str(cutoff_utc),))
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return None

    def db_info(self):
        """-> dict：给界面显示「库在哪、能不能用、为什么不能用」。"""
        info = {"path": self.db_path, "usable": False, "err": None,
                "wal": "", "migrate_err": getattr(self, "migrate_error", None)}
        try:
            if not self._ready:
                self.init()
            info["usable"] = bool(self._ready)
            if not self._ready:
                info["err"] = self.last_error or "初始化失败"
                return info
            info["wal"] = self.journal_mode()
            return info
        except Exception as e:
            info["err"] = "%s: %s" % (e.__class__.__name__, e)
            return info

    def journal_mode(self):
        """返回当前 WAL 模式字符串（诊断用；预期 'wal'）。"""
        try:
            conn = self._connect()
            try:
                row = conn.execute("PRAGMA journal_mode").fetchone()
                return row[0] if row else ""
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return ""

    # ------------------------------------------------------------ seq 持久化
    def get_meta_int(self, key, default=0):
        try:
            if not self._ready and not self.init():
                return default
            conn = self._connect()
            try:
                row = conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
                return int(row[0]) if row else default
            finally:
                conn.close()
        except Exception:
            return default

    def set_meta_int(self, key, value):
        try:
            if not self._ready and not self.init():
                return False
            conn = self._connect()
            try:
                conn.execute("INSERT OR REPLACE INTO meta(k,v) VALUES(?,?)",
                             (key, str(int(value))))
                conn.commit()
                return True
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return False

    # ------------------------------------------------------------ 维护
    def checkpoint(self):
        """WAL 检查点，防 -wal 无限增长。建议每天一次。"""
        try:
            if not self._ready and not self.init():
                return False
            conn = self._connect()
            try:
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                return True
            finally:
                conn.close()
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return False

    # ------------------------------------------------------------ 导出
    def export_csv(self, path, limit=None):
        """把全表导出成 CSV（替代"Excel 当库"的读路径，按需导出）。"""
        import csv
        try:
            if not self._ready and not self.init():
                return False
            conn = self._connect()
            try:
                conn.row_factory = sqlite3.Row
                sql = "SELECT * FROM measurement ORDER BY id ASC"
                if limit:
                    sql += " LIMIT %d" % int(limit)
                rows = conn.execute(sql).fetchall()
            finally:
                conn.close()
            cols = ["id", "ts_utc", "seq", "station", "part_no", "result",
                    "values_json", "image_path", "acked", "retry_count", "last_error"]
            with open(path, "w", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                w.writerow(cols)
                for r in rows:
                    w.writerow([r[c] for c in cols])
            return True
        except Exception as e:
            self.last_error = "%s: %s" % (e.__class__.__name__, e)
            return False


# ------------------------------------------------------------------ 自测
if __name__ == "__main__":
    import tempfile
    d = tempfile.mkdtemp(prefix="lwstore_")
    p = os.path.join(d, "t.db")
    s = MeasurementStore(p)
    print("init:", s.init())
    print("count(empty):", s.count())
    r1 = s.record("OK", {"d2": 8.376}, seq=1, station="ST1")
    r2 = s.record("NG", {"d2": 8.300}, seq=2, station="ST1")
    print("rowids:", r1, r2)
    r1b = s.record("OK", {"x": 1}, seq=1, station="ST1")   # 重复
    print("dup returns same id:", r1b == r1, r1b)
    print("count:", s.count())
    print("pending:", len(s.pending()))
    s.mark_acked(r1)
    print("count acked=1:", s.count(acked=1), "acked=0:", s.count(acked=0))
    csv_path = os.path.join(d, "out.csv")
    print("export:", s.export_csv(csv_path), os.path.getsize(csv_path), "bytes")
    print("checkpoint:", s.checkpoint())
    print("recent:", [r["result"] for r in s.recent()])
    print("meta:", s.set_meta_int("seq", 77), s.get_meta_int("seq"))
    print("last_error:", s.last_error)
