"""Python 3.10+. Snapshot checks work without dependencies. Conversion uses Wadachi 0.1."""
import argparse, json, hashlib, sys, re, tempfile
from pathlib import Path
from datetime import datetime

def require(test, error):
    if not test:
        raise ValueError(error)

def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f"duplicate key {key!r}")
        out[key] = value
    return out

def reject(value):
    raise ValueError(f"unsupported number {value}, store precise values as strings")

def integer(value):
    return int(value) if abs(int(value)) < 2**53 else reject(value)

def read(data):
    require(data.endswith(b'\n') and b'\r' not in data, 'use LF including final LF')
    offset = 0
    for i, line in enumerate(data[:-1].split(b'\n'),1):
        try:
            r = json.loads(line.decode(), object_pairs_hook=unique, parse_constant=reject,
                           parse_float=reject, parse_int=integer)
            json.dumps(r,ensure_ascii=False).encode()
            require(isinstance(r,dict), 'expected object')
            require(r.get('role') in ('user','assistant','tool','tool_call'), 'invalid role')
            require(isinstance(r.get('content'),str), 'content must be a string')
            require(isinstance(r.get('uncertain',False),bool), 'uncertain must be boolean')
            require(not set(r).intersection(('kind','t','seq','turn','src','actor','timestamp')), 'reserved field')
            for k in ('source_time','estimated_time','estimate_basis','captured_at','tool','call_id'):
                if k in r:
                    require(isinstance(r[k],str) and r[k].strip(), f'invalid {k}')
            require(('estimated_time' in r)==('estimate_basis' in r), 'estimate needs basis')
            require(not ('source_time' in r and 'estimated_time' in r), 'conflicting times')
            if 'captured_at' in r:
                require(re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ',r['captured_at']), 'bad capture time')
                datetime.strptime(r['captured_at'],'%Y-%m-%dT%H:%M:%SZ')
        except ValueError as e:
            raise ValueError(f'line {i}: {e}') from e
        yield offset,r
        offset += len(line)+1

def validate(path):
    from wadachi.validate import validate_path
    problems = validate_path(path)
    for problem in problems:
        print(problem,file=sys.stderr)
    require(not problems,'Wadachi validation failed')

def convert(data,rows,root,key):
    from wadachi import dumps, session_id, event_id
    from wadachi.times import from_source
    require(re.fullmatch('[A-Za-z0-9][A-Za-z0-9_-]{0,119}',key),'use a unique safe archive key')
    folder = root.absolute()/'sources'/key
    folder.mkdir(parents=True,exist_ok=True)
    source = folder/'conversation.jsonl'
    with source.open('xb') as f:
        f.write(data)
    path = source.as_posix()
    home = Path.home().as_posix().rstrip('/')+'/'
    if path.startswith(home):
        path = '~/'+path[len(home):]
    name = 'web-chat-model'
    sid = session_id(name,path=path)
    header = dict(type='session',format='wadachi/0.1',id=sid,harness=dict(name=name),
        converter=dict(name='web-chat-snapshot',version='1.0'),
        files=dict(f1=dict(path=path,role='record',format='web-chat-jsonl',sha256=hashlib.sha256(data).hexdigest())),
        x={'web_chat':dict(origin='model_transcription',completeness='unknown',archive_key=key)})
    lines = [dumps(header)]
    turn = 0
    for seq,(offset,r) in enumerate(rows):
        role = r['role']
        typ,actor = {'user':('prompt','human'),'assistant':('assistant_text','agent'),
                     'tool':('tool_result','tool'),'tool_call':('tool_call','agent')}[role]
        turn += int(typ=='prompt')
        src = f'f1:{offset}'
        body = {} if role=='tool_call' else dict(text=r['content'])
        if role in ('tool_call','tool'):
            tool = r.get('tool','')
            body['kind'] = 'mcp' if tool.startswith('mcp__') else {
                'read_file':'read','write_file':'write','edit_file':'edit','shell':'shell',
                'search_files':'search','fetch_url':'fetch','spawn_agent':'subagent'}.get(tool,'other')
            for k in ('tool','call_id'):
                if k in r:
                    body[k]=r[k]
            if role=='tool_call' and isinstance(r.get('args'),dict):
                body['args']=r['args']
        e = dict(id=event_id(sid,src),seq=seq,turn=turn,type=typ,actor=actor,src=src,data=body,raw=r)
        t = from_source(r.get('source_time',''))
        if t and not r.get('uncertain'):
            e['t']=t
        lines.append(dumps(e))
    payload=('\n'.join(lines)+'\n').encode()
    target=root/'sessions'/(sid+'.jsonl')
    target.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        test=Path(tmp)/target.name
        test.write_bytes(payload)
        validate(test)
        for line,(offset,r) in zip(lines[1:],rows,strict=True):
            e=json.loads(line)
            require(e['raw']==r and e['src']==f'f1:{offset}','snapshot mismatch')
            if r['role']!='tool_call':
                require(e['data']['text']==r['content'],'text mismatch')
        require(source.read_bytes()==data,'source changed')
        with target.open('xb') as f:
            f.write(payload)
    print('Wadachi OK:',target)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('file',type=Path)
    g=p.add_mutually_exclusive_group()
    g.add_argument('--session',action='store_true',help='validate an existing Wadachi session')
    g.add_argument('--convert',metavar='UNIQUE_KEY',help='create and validate a new model snapshot archive')
    p.add_argument('--store',type=Path,default=Path('store'))
    a=p.parse_args()
    if a.session:
        validate(a.file)
        print('Wadachi structure OK')
        return
    data=a.file.read_bytes()
    rows=list(read(data))
    print('Snapshot OK:',len(rows),'records, uncertain:',sum(r.get('uncertain',False) for _,r in rows),
          'estimates:',sum('estimated_time' in r for _,r in rows))
    print('Original accuracy and completeness unverified.')
    if a.convert is not None:
        convert(data,rows,a.store,a.convert)

if __name__=='__main__':
    try:
        main()
    except (ValueError,OSError,ImportError,TypeError) as e:
        sys.exit(f'Error: {e}')
