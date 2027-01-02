-- بصمة كل ملف مرفوع (محتواه في KV)، وتفاصيل كل منافسة في صف مستقل
CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, hash TEXT NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS details (ref TEXT PRIMARY KEY, hash TEXT NOT NULL, body TEXT NOT NULL, updated TEXT NOT NULL);
