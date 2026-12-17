"""Independent TLS audit sink. Deploy on a separate host/account for a meaningful trust boundary."""
import hashlib,hmac,json,os,sqlite3
from pathlib import Path
from fastapi import FastAPI,Header,HTTPException
from pydantic import BaseModel,Field,ConfigDict

app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
class Event(BaseModel):
    model_config=ConfigDict(extra='forbid')
    id:int=Field(gt=0)
    at:float
    event:str=Field(max_length=200)
    subject_hash:str=Field(pattern='^[a-f0-9]{64}$')
    metadata:str=Field(max_length=10000)
    previous:str=Field(max_length=64)
    digest:str=Field(pattern='^[a-f0-9]{64}$')
class Batch(BaseModel):events:list[Event]=Field(min_length=1,max_length=100)

@app.post('/events')
def ingest(batch:Batch,authorization:str=Header(default='')):
    keys=json.loads(Path(os.environ['AUDIT_COLLECTOR_TOKENS_FILE']).read_text())
    supplied=authorization.removeprefix('Bearer ')
    stream=next((name for name,value in keys.items() if hmac.compare_digest(supplied,value)),None)
    if stream is None:raise HTTPException(401,'Invalid collector credentials')
    path=Path(os.environ['AUDIT_COLLECTOR_DB']);path.parent.mkdir(parents=True,exist_ok=True)
    with sqlite3.connect(path,timeout=10) as c:
        os.chmod(path,0o600)
        c.executescript('''PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS anchor(stream TEXT,id INTEGER,digest TEXT,body TEXT,PRIMARY KEY(stream,id));
        CREATE TRIGGER IF NOT EXISTS no_anchor_updates BEFORE UPDATE ON anchor BEGIN SELECT RAISE(ABORT,'Append-only anchor'); END;
        CREATE TRIGGER IF NOT EXISTS no_anchor_deletes BEFORE DELETE ON anchor BEGIN SELECT RAISE(ABORT,'Append-only anchor'); END;
        ''')
        c.execute('BEGIN IMMEDIATE')
        for e in batch.events:
            existing=c.execute('SELECT body FROM anchor WHERE stream=? AND id=?',(stream,e.id)).fetchone()
            body=json.dumps(e.model_dump(),sort_keys=True,separators=(',',':'))
            if existing:
                if existing[0]!=body:raise HTTPException(409,'Previously anchored event was altered')
                continue
            head=c.execute('SELECT id,digest FROM anchor WHERE stream=? ORDER BY id DESC LIMIT 1',(stream,)).fetchone()
            if e.id!=(head[0]+1 if head else 1) or e.previous!=(head[1] if head else ''):raise HTTPException(409,'Audit stream is missing or reordering events')
            c.execute('INSERT INTO anchor VALUES(?,?,?,?)',(stream,e.id,e.digest,body))
    return {'accepted':len(batch.events)}
