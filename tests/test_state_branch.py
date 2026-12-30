"""خطوتا استعادة القاعدة وحفظها في rased.yml تُشغَّلان كما هما على مستودع محلي بدل GitHub."""
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
GIT_BASH = Path("C:/Program Files/Git/bin/bash.exe")
BASH = str(GIT_BASH) if GIT_BASH.exists() else shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH or not shutil.which("git"), reason="يلزم bash وgit")


def _script(name: str) -> str:
    """نص ‎run‎ للخطوة من ملف المسار نفسه."""
    lines = (ROOT / ".github/workflows/rased.yml").read_text(encoding="utf-8").splitlines()
    i = next(n for n, x in enumerate(lines) if name in x and "- name:" in x)
    i = next(n for n in range(i, len(lines)) if lines[n].strip() == "run: |") + 1
    out = []
    while i < len(lines) and (not lines[i].strip() or lines[i].startswith(" " * 10)):
        out.append(lines[i][10:])
        i += 1
    return "\n".join(out).replace("${{ github.token }}", "x").replace("${{ github.repository }}", "o/r")


class Runner:
    def __init__(self, tmp: Path):
        self.tmp, self.remote, self.n = tmp, tmp / "remote.git", 0
        subprocess.run(["git", "init", "-q", "--bare", str(self.remote)], check=True)
        self.cfg = tmp / "gitconfig"
        self.cfg.write_text(f'[url "{self.remote.as_posix()}"]\n\tinsteadOf = https://x-access-token:x@github.com/o/r.git\n')

    def start(self):
        self.n += 1
        self.work, self.temp, self.out = (self.tmp / f"{k}{self.n}" for k in ("work", "temp", "out"))
        self.work.mkdir(), self.temp.mkdir(), self.out.write_text("")
        subprocess.run(["git", "init", "-q"], cwd=self.work, check=True)
        subprocess.run(["git", "remote", "add", "origin", str(self.remote)], cwd=self.work, check=True)

    def step(self, name, **env):
        f = self.temp / "step.sh"
        f.write_text(_script(name), encoding="utf-8", newline="\n")
        return subprocess.run([BASH, "-e", f.as_posix()], cwd=self.work, capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "RASED_DB_KEY": "k" * 32, "RUNNER_TEMP": self.temp.as_posix(),
                                   "GITHUB_WORKSPACE": self.work.as_posix(), "GITHUB_OUTPUT": self.out.as_posix(),
                                   "GIT_CONFIG_GLOBAL": self.cfg.as_posix(), **env})

    def restore(self):
        return self.step("استعادة قاعدة البيانات")

    def save(self):
        sha = self.out.read_text().strip().removeprefix("sha=")
        return self.step("حفظ قاعدة البيانات", STATE_SHA=sha)

    def write(self, value):
        c = sqlite3.connect(self.work / "state" / "rased.db")
        c.execute("CREATE TABLE IF NOT EXISTS x(v)")
        c.execute("INSERT INTO x VALUES(?)", (value,))
        c.commit(), c.close()

    def values(self):
        c = sqlite3.connect(self.work / "state" / "rased.db")
        try:
            return [r[0] for r in c.execute("SELECT v FROM x")]
        finally:
            c.close()

    def head(self):
        return subprocess.run(["git", "-C", str(self.remote), "rev-parse", "refs/heads/state"],
                              capture_output=True, text=True).stdout.strip()


@pytest.fixture
def runner(tmp_path):
    r = Runner(tmp_path)
    r.start()
    first = r.restore()
    assert first.returncode == 0, first.stderr
    assert not (r.work / "state" / "rased.db").exists()          # أول تشغيل حقيقي: لا فرع
    r.write("قديم")
    saved = r.save()
    assert saved.returncode == 0, saved.stderr
    return r


def test_database_survives_from_run_to_run(runner):
    for value in ("ثانٍ", "ثالث"):
        runner.start()
        assert runner.restore().returncode == 0
        runner.write(value)
        saved = runner.save()
        assert saved.returncode == 0, saved.stderr
    runner.start()
    runner.restore()
    assert runner.values() == ["قديم", "ثانٍ", "ثالث"]


def test_connection_failure_is_not_a_first_run(runner):
    runner.start()
    away = runner.remote.rename(runner.tmp / "away.git")
    assert runner.restore().returncode != 0                      # يتوقف التشغيل قبل إنشاء قاعدة
    away.rename(runner.remote)


def test_run_that_did_not_restore_cannot_replace_saved_database(runner):
    before = runner.head()
    runner.start()
    (runner.work / "state").mkdir()
    runner.write("فارغة")
    assert runner.save().returncode != 0
    assert runner.head() == before
