"""Isolated GitHub Actions steps. No plaintext award export in the site."""
import os,json,secrets,sqlite3,sys
from pathlib import Path
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from . import awards,db,timeutil

def derive(master, purpose):
    if len(master)<24:
        raise ValueError("Missing vault secret")
    return HKDF(algorithm=hashes.SHA256(),length=32,salt=None,info=b"rased/v1/"+purpose).derive(master)

def seal(master,purpose,data):
    nonce=secrets.token_bytes(12)
    return nonce+AESGCM(derive(master,purpose)).encrypt(nonce,json.dumps(data,ensure_ascii=False).encode(),purpose)

def unpack(master,purpose,blob):
    return json.loads(AESGCM(derive(master,purpose)).decrypt(blob[:12],blob[12:],purpose))

def snapshot(con):
    return [list(r) for r in con.execute("""SELECT w.meta,h.observed,h.snapshot FROM award_watch w
        JOIN award_history h ON h.ref=w.ref AND w.revision=h.revision""")]

def restore(con,rows):
    con.execute("BEGIN IMMEDIATE")
    try:
        for raw,observed,data in rows:
            meta=json.loads(raw)
            ref=meta["ref"]
            if con.execute("SELECT 1 FROM award_watch WHERE ref=? AND revision>0",(ref,)).fetchone():
                continue
            awards.enqueue(con,meta,observed)
            awards.save(con,ref,json.loads(data),timeutil.from_iso(observed))
        con.commit()
    except Exception:
        con.rollback()
        raise

def publish(con,master,site):
    api=site/"api"
    if (api/"awards.json").exists():
        raise ValueError("Unexpected public export")
    (api/"awards.bin").write_bytes(seal(master,b"reader",awards.export(con)))

if __name__=="__main__":
    master=os.environ["RASED_DB_KEY"].strip().encode()
    con=db.connect(Path("state/rased.db"))
    if sys.argv[1]=="restore":
        restore(con,unpack(master,b"initial",Path("scripts/initial.bin").read_bytes()))
    elif sys.argv[1]=="publish":
        publish(con,master,Path("site"))
    else:
        raise ValueError("Unknown mode")
    con.close()
