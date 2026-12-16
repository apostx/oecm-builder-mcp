from __future__ import annotations
import json
import sqlite3
import os
import re
import zlib
from hashlib import sha256
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone

COLLECTIONS = '''relationships domains groups people systems components actors interfaces interactions environments resources deployments logSources repositories dataStores tables dataSnapshots types operations messages channels securitySchemes sources glossaries topics terms documents flows views styles'''.split()
KINDS = ('project', 'observation', 'evidence', 'question', 'claim', 'checkpoint', 'coverage', 'quality_review')

def now():
    return datetime.now(timezone.utc).isoformat()

def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':'))

def load(value):
    return json.loads(value)

def history_data(data):
    # SQLite's TEXT affinity also supports BLOBs. Keep small records as JSON
    # and compress larger snapshots only when it reduces their size.
    raw = data.encode('utf-8')
    if len(raw) >= 4096:
        compressed = zlib.compress(raw, 1)
        if len(compressed) < len(raw): return compressed
    return data

def history_load(value):
    return load(zlib.decompress(value) if isinstance(value, bytes) else value)

def pointer(path):
    if path == '': return []
    if not isinstance(path, str) or not path.startswith('/') or re.search(r'~(?![01])', path):
        raise ValueError('Expected RFC 6901 JSON pointer')
    return [p.replace('~1', '/').replace('~0', '~') for p in path[1:].split('/')]

def index(part, size, append=False):
    if append and part == '-': return size
    if not re.fullmatch(r'0|[1-9][0-9]*', part): raise ValueError('Invalid array index')
    n = int(part)
    if n >= size + int(append): raise ValueError('Array index out of bounds')
    return n

def get(node, path):
    for key in pointer(path):
        if isinstance(node, list): node = node[index(key, len(node))]
        elif isinstance(node, dict): node = node[key]
        else: raise ValueError('Cannot traverse scalar')
    return node

def patch(root, operations):
    for op in operations:
        path = op['path']; parts = pointer(path); action = op['op']
        if not parts or parts[0] == 'oecm': raise ValueError('Use import or migration to replace root/version')
        if action == 'test':
            if dump(get(root, path)) != dump(op['value']): raise ValueError('JSON test failed: ' + path)
            continue
        parent = get(root, '/' + '/'.join(path.split('/')[1:-1])) if len(parts) > 1 else root
        key = parts[-1]
        if isinstance(parent, list):
            i = index(key, len(parent), action == 'add')
            if action == 'add': parent.insert(i, op['value'])
            elif action == 'remove': del parent[i]
            elif action == 'replace': parent[i] = op['value']
            else: raise ValueError('Unknown patch operation')
        elif isinstance(parent, dict):
            if action == 'add': parent[key] = op['value']
            elif action == 'remove': del parent[key]
            elif action == 'replace':
                if key not in parent: raise ValueError('Missing member: ' + path)
                parent[key] = op['value']
            else: raise ValueError('Unknown patch operation')
        else: raise ValueError('Cannot edit scalar parent')
    return root

def check_model(model):
    if not isinstance(model, dict) or not isinstance(model.get('oecm'), str) or not re.fullmatch(r'\d+\.\d+', model['oecm']):
        raise ValueError('Expected bundled OECM object with MAJOR.MINOR version')
    def walk(v):
        if isinstance(v, dict):
            if '$include' in v or '$includeText' in v: raise ValueError('Resolve includes using trusted OECM CLI before import')
            for item in v.values(): walk(item)
        elif isinstance(v, list):
            for item in v: walk(item)
    def check_nested(v):
        # OECM also permits a model filename as shorthand for an include.
        # Interpret this only at model boundaries, not in extension data.
        if not isinstance(v, dict): return
        children = v.get('models')
        if isinstance(children, list):
            for child in children:
                if isinstance(child, str):
                    raise ValueError('Resolve nested model file references before import')
                check_nested(child)
    check_nested(model)
    walk(model)
    return dump(model)

class Conflict(ValueError): pass

class Store:
    def __init__(self, path):
        path = Path(path).expanduser().resolve()
        path.parent.mkdir(parents=True, exist_ok=True)
        # Private by default on POSIX; pre-existing file permissions are owner's responsibility.
        fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600); os.close(fd)
        self.db = sqlite3.connect(path, timeout=15, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA busy_timeout=15000')
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('PRAGMA foreign_keys=ON')
        with self.tx():
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version > 2: raise ValueError('Database schema newer than builder')
            if version == 0:
                for sql in [
                    'CREATE TABLE model (singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision INTEGER NOT NULL, data TEXT NOT NULL)',
                    'CREATE TABLE history (revision INTEGER PRIMARY KEY, actor TEXT NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL, previous_version TEXT, version TEXT NOT NULL, data TEXT NOT NULL)',
                    'CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL, revision INTEGER NOT NULL, status TEXT NOT NULL, data TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, model_revision INTEGER NOT NULL)',
                    'CREATE INDEX records_filter ON records(kind,scope,status,id)',
                    'CREATE TABLE record_history (id TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, status TEXT NOT NULL, model_revision INTEGER NOT NULL, PRIMARY KEY(id,revision))',
                    'CREATE TABLE decisions (id TEXT PRIMARY KEY, target TEXT NOT NULL, selected TEXT, claims TEXT NOT NULL, rationale TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL, model_revision INTEGER NOT NULL)',
                    'CREATE TABLE requests (id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL)',
                ]: self.db.execute(sql)
                self.db.execute('INSERT INTO model VALUES(1,0,?)', (dump({'oecm':'1.0'}),))
                self.db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?)',(0,'system','initial model',now(),'init',None,'1.0',dump({'oecm':'1.0'})))
            if version < 2:
                # v1 rows remain readable; only new large model history snapshots
                # use compressed BLOBs. No destructive data rewrite is needed.
                self.db.execute("CREATE INDEX IF NOT EXISTS claims_target ON records(json_extract(data,'$.target')) WHERE kind='claim'")
                self.db.execute('CREATE INDEX IF NOT EXISTS decisions_target ON decisions(target)')
                self.db.execute('PRAGMA user_version=2')

    @contextmanager
    def tx(self, write=True):
        self.db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK'); raise

    def snapshot(self):
        r=self.db.execute('SELECT revision,data FROM model WHERE singleton=1').fetchone()
        return {'revision':r['revision'],'model':load(r['data'])}

    def revision(self):
        return self.db.execute('SELECT revision FROM model WHERE singleton=1').fetchone()[0]

    def read(self, path='', revision=None):
        s = self.snapshot() if revision is None else self.historical(revision)
        value = get(s['model'], path)
        return {'revision':s['revision'],'path':path,'value':value}

    def historical(self, revision):
        r=self.db.execute('SELECT * FROM history WHERE revision=?',(revision,)).fetchone()
        if not r: raise ValueError('Unknown revision')
        return {'revision':r['revision'],'model':history_load(r['data'])}

    def change(self, expected, model, actor, reason, kind):
        # Caller holds write transaction.
        current=self.db.execute('SELECT model.revision, history.version FROM model JOIN history ON history.revision=model.revision WHERE model.singleton=1').fetchone()
        if current['revision'] != expected: raise Conflict(f'Model revision conflict: current={current["revision"]}, expected={expected}; reread and reconcile')
        rev=expected+1; data=check_model(model)
        self.db.execute('UPDATE model SET revision=?,data=? WHERE singleton=1',(rev,data))
        self.db.execute('INSERT INTO history VALUES(?,?,?,?,?,?,?,?)',(rev,actor,reason,now(),kind,current['version'],model['oecm'],history_data(data)))
        return {'revision':rev,'oecm':model['oecm']}

    def mutate(self, request_id, arguments, action, prepare=None):
        fp=sha256(dump(arguments).encode()).hexdigest()
        def replay():
            old=self.db.execute('SELECT * FROM requests WHERE id=?',(request_id,)).fetchone()
            if old:
                if old['fingerprint']!=fp: raise Conflict('Request ID reused with different arguments')
                return True, load(old['result'])
            return False, None
        if prepare is not None:
            # Slow external validation/migration must not block other agents'
            # writes. The action rechecks revisions under the write lock.
            hit,result=replay()
            if hit: return result
            try:
                prepared=prepare()
            except Exception:
                hit,result=replay()
                if hit: return result
                raise
        with self.tx():
            hit,result=replay()
            if hit: return result
            result=action(prepared) if prepare is not None else action()
            self.db.execute('INSERT INTO requests VALUES(?,?,?)',(request_id,fp,dump(result)))
            return result

    def put_record(self, id, kind, scope, status, data, actor, expected):
        if kind not in KINDS: raise ValueError('Unknown record kind')
        if kind in ('claim','evidence') and expected != 0: raise ValueError('Claims/evidence are immutable; create a new record')
        if kind=='claim':
            if not isinstance(data.get('target'),str) or not data['target']: raise ValueError('Claim needs stable target key')
            if 'value' not in data and data.get('absent') is not True: raise ValueError('Claim needs value or absent=true')
            if 'value' in data and data.get('absent') is True: raise ValueError('Claim cannot have both value and absent=true')
            refs=data.get('evidenceIds',[])
            if not isinstance(refs,list) or not all(isinstance(x,str) for x in refs): raise ValueError('evidenceIds must be string IDs')
            for ref in refs:
                if self.record(ref)['kind']!='evidence': raise ValueError('Invalid evidence ID: '+ref)
        if kind=='coverage' and status not in ('unexamined','partial','covered','not_applicable'): raise ValueError('Invalid coverage status')
        old=self.db.execute('SELECT * FROM records WHERE id=?',(id,)).fetchone()
        current=old['revision'] if old else 0
        if current!=expected: raise Conflict(f'Record revision conflict: current={current}, expected={expected}')
        if old and (old['kind']!=kind or old['scope']!=scope): raise ValueError('Record kind and scope are immutable')
        rev=current+1; at=now(); body=dump(data); model_revision=self.revision()
        self.db.execute('INSERT INTO records VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET revision=excluded.revision,status=excluded.status,data=excluded.data,actor=excluded.actor,at=excluded.at,model_revision=excluded.model_revision',(id,kind,scope,rev,status,body,actor,at,model_revision))
        self.db.execute('INSERT INTO record_history VALUES(?,?,?,?,?,?,?)',(id,rev,body,actor,at,status,model_revision))
        return {'id':id,'revision':rev}

    @staticmethod
    def decoded(r):
        d=dict(r); d['data']=load(d['data']); return d

    def record(self,id):
        r=self.db.execute('SELECT * FROM records WHERE id=?',(id,)).fetchone()
        if not r: raise ValueError('Unknown record: '+id)
        return self.decoded(r)

    def records(self, kind=None, scope=None, status=None, search=None, after='', limit=50, include_data=True):
        where=['id > ?']; args=[after]
        for k,v in [('kind',kind),('scope',scope),('status',status)]:
            if v is not None: where.append(k+' = ?'); args.append(v)
        if search is not None:
            where.append('(instr(lower(data),lower(?)) > 0 OR instr(lower(id),lower(?)) > 0 OR instr(lower(scope),lower(?)) > 0)'); args += [search]*3
        columns='*' if include_data else 'id,kind,scope,revision,status,actor,at,model_revision'
        rows=self.db.execute('SELECT '+columns+' FROM records WHERE '+' AND '.join(where)+' ORDER BY id LIMIT ?',(*args,limit+1)).fetchall()
        return {'records':[self.decoded(r) if include_data else {k:v for k,v in dict(r).items() if k!='data'} for r in rows[:limit]],'nextAfter':rows[limit-1]['id'] if len(rows)>limit else None}

    def claims(self,target):
        rows=self.db.execute("SELECT * FROM records WHERE kind='claim' AND json_extract(data,'$.target')=? ORDER BY id",(target,)).fetchall()
        return [self.decoded(r) for r in rows]

    def decide(self,id,target,selected,claim_ids,rationale,actor,expected,operations=None):
        # Snapshot all currently known alternatives: cannot accidentally decide over a stale set.
        claims=self.claims(target); actual={c['id'] for c in claims}
        if not actual or actual!=set(claim_ids): raise Conflict('Claim set changed or incomplete; reread target claims')
        if selected is not None and selected not in actual: raise ValueError('Selected claim is not a candidate')
        if expected!=self.revision(): raise Conflict('Model revision changed; reread')
        if operations and selected is None: raise ValueError('Cannot promote an unresolved decision')
        if operations:
            result=self.change(expected,patch(self.snapshot()['model'],operations),actor,rationale,'resolution')
            rev=result['revision']
        else: rev=expected
        self.db.execute('INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?)',(id,target,selected,dump(sorted(actual)),rationale,actor,now(),rev))
        return {'decisionId':id,'revision':rev,'selected':selected}

    def target(self,target):
        claims=self.claims(target)
        rows=self.db.execute('SELECT * FROM decisions WHERE target=? ORDER BY rowid DESC',(target,)).fetchall()
        decisions=[dict(r,claims=load(r['claims'])) for r in rows]
        current=decisions[0] if decisions else None
        values={dump({'absent':True}) if c['data'].get('absent') is True else dump({'value':c['data']['value']}) for c in claims}
        resolved=bool(current and current['selected'] and set(current['claims'])=={c['id'] for c in claims})
        return {'target':target,'claims':claims,'decisions':decisions,'contradiction':len(values)>1,'resolved':resolved}

    def report(self, snapshot=None):
        s=self.snapshot() if snapshot is None else snapshot; counts={c:0 for c in COLLECTIONS}
        def visit(m):
            for c in counts:
                if isinstance(m.get(c),dict): counts[c]+=len(m[c])
            for child in m.get('models',[]) if isinstance(m.get('models',[]),list) else []:
                if isinstance(child,dict): visit(child)
        visit(s['model'])
        by_status=[dict(r) for r in self.db.execute('SELECT kind,scope,status,count(*) AS count FROM records GROUP BY kind,scope,status')]
        targets=[r[0] for r in self.db.execute("SELECT DISTINCT json_extract(data,'$.target') FROM records WHERE kind='claim'")]
        unresolved=[]
        for t in targets:
            result=self.target(t)
            if not result['resolved'] and result['contradiction']: unresolved.append(t)
        return {'revision':s['revision'],'oecm':s['model']['oecm'],'collectionCounts':counts,'recordCounts':by_status,'unresolvedContradictionTargets':unresolved,'note':'Counts are not proof of completeness. Use explicit coverage records; missing coverage means unknown.'}
