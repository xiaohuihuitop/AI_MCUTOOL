"""AI:有界数据及任务中断的接口验证。"""
import sqlite3

from mcutool.data import History, JobStore


def test_history_reports_exact_overwrite_without_consuming_other_reader():
    """AI:三个条目容量写五次，旧游标明确缺失两条。@return 无。"""
    history = History(capacity=3)
    for value in [10, 20, 30, 40, 50]:
        history.append({"value": value})
    first = history.read(0, 2)
    assert first == {"items": [{"value": 30, "cursor": 3}, {"value": 40, "cursor": 4}], "next": 4, "lost": 2}
    assert history.read(0, 2) == first
    assert history.read(4)["items"] == [{"value": 50, "cursor": 5}]


def test_history_reads_only_requested_window_after_rollover():
    """AI:核对缓存两端及中段分页，最新游标不再遍历旧记录。@return 无。"""
    history = History(capacity=6000)
    for value in range(6200):
        history.append({"value": value})
    for after in (0, 200, 201, 3140, 3199, 5999, 6185, 6200):
        page = history.read(after, 15)
        assert [item["value"] for item in page["items"]] == list(range(max(200, after), min(6200, max(200, after) + 15)))
        assert page["next"] == min(6200, max(200, after) + 15)
        assert page["lost"] == max(0, 200 - after)
    tiny = History(byte_limit=1)
    tiny.append({"value": 1})
    assert tiny.read() == {"items": [], "next": 1, "lost": 1}


def test_backend_restart_marks_unfinished_journal_unknown(tmp_path):
    """AI:持久任务重启后保留未知，不重新执行。@param tmp_path 数据目录。@return 无。"""
    path = tmp_path / "jobs.sqlite3"
    jobs = JobStore(path)
    jobs.accept("request-a", "fingerprint", {"method": "keys.run"})
    jobs.update("request-a", state="running", action_id=42)
    jobs.close()
    recovered = JobStore(path)
    assert recovered.get("request-a")["state"] == "unknown"
    assert recovered.get("request-a")["action_id"] == 42
    recovered.close()


def test_recent_jobs_on_existing_database_has_bounded_work(tmp_path):
    """AI:旧库升级后查询最近任务的工作量只随返回条数增长。@param tmp_path 隔离目录。@return 无。"""
    path = tmp_path / "jobs.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE jobs (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, body TEXT NOT NULL, created REAL NOT NULL)")
    db.executemany("INSERT INTO jobs VALUES (?, 'test', ?, ?)",
                   ((str(i), '{"state":"succeeded","n":%d}' % i, i) for i in range(2000)))
    db.commit()
    db.close()
    jobs = JobStore(path)
    try:
        # AI:对查询指令数设上限，避免用不同机器上的绝对耗时判断全表扫描。
        jobs.db.set_progress_handler(lambda: 1, 2000)
        assert [row["n"] for row in jobs.recent(30)] == list(range(1999, 1969, -1))
    finally:
        jobs.close()
