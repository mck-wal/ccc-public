"""Compute turn metrics in one bounded pass without retaining messages."""
import json
import os
import re
try:
    from .usage_scope import fingerprint,MAX_SIGNATURES
except ImportError:  # standalone accounting reader
    from usage_scope import fingerprint,MAX_SIGNATURES
from datetime import datetime

_KEYS = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens', 'total_tokens')
_LIMIT=4*1024*1024


# For huge tool output records, discard long string values but retain all JSON
# structure and type tags. Ordinary unknown/ambiguous large lines remain gaps.
# This also handles native event_msg/item_completed (a UI event, not token data).
_OPAQUE_HEAD=re.compile(rb'^\s*\{\s*"timestamp"\s*:\s*"[0-9TtZz:+.\-]{10,48}"\s*,\s*'
                        rb'(?:"ordinal"\s*:\s*\d{1,20}\s*,\s*)?'
                        rb'"type"\s*:\s*"(?:response_item|event_msg)"\s*,\s*"payload"\s*:\s*\{')
_STRING_SPECIAL=re.compile(rb'["\\\x00-\x1f]')
_PROJECTION_LIMIT=65536


def _distinct(pairs):
    obj=dict(pairs)
    if len(obj)!=len(pairs):
        raise ValueError("ambiguous duplicate JSON key")
    return obj


class _OpaqueLine:
    """Bounded projection of one native record, not a second accounting parser."""
    def __init__(self):
        self.doc=bytearray()
        self.token=bytearray()
        self.quoted=self.long=self.escape=self.bad=False
        self.hex_digits=0

    @classmethod
    def start(cls,data,enabled):
        if not enabled or not _OPAQUE_HEAD.match(data,0,min(len(data),512)):
            return None
        scan=cls()
        scan.feed(data)
        return scan

    def _span(self,data,start,end):
        if self.quoted:
            if not self.long:
                if len(self.token)+end-start<=192:
                    self.token.extend(data[start:end])
                else:
                    self.token.clear()
                    self.long=True
        elif len(self.doc)+end-start>_PROJECTION_LIMIT:
            self.bad=True
        else:
            self.doc.extend(data[start:end])

    def feed(self,data):
        pos=0
        while pos<len(data) and not self.bad:
            if not self.quoted:
                at=data.find(b'"',pos)
                end=at if at>=0 else len(data)
                self._span(data,pos,end)
                if at<0:
                    return
                self.quoted=True
                self.long=self.escape=False
                self.token.clear()
                pos=at+1
                continue
            if self.hex_digits:
                if data[pos] not in b'0123456789ABCDEFabcdef':
                    self.bad=True
                    return
                self._span(data,pos,pos+1)
                self.hex_digits-=1
                pos+=1
                continue
            if self.escape:
                if data[pos] not in b'"\\/bfnrtu':
                    self.bad=True
                    return
                self.hex_digits=4 if data[pos]==117 else 0
                self._span(data,pos,pos+1)
                self.escape=False
                pos+=1
                continue
            found=_STRING_SPECIAL.search(data,pos)
            end=found.start() if found else len(data)
            self._span(data,pos,end)
            if found is None:
                return
            ch=data[end]
            pos=end+1
            if ch==92:
                self._span(data,end,pos)
                self.escape=True
            elif ch==34:
                self.doc.extend(b'"<oversize>"' if self.long else b'"'+self.token+b'"')
                self.quoted=False
                self.bad=len(self.doc)>_PROJECTION_LIMIT
            else:
                self.bad=True

    def complete(self):
        if self.bad or self.quoted:
            return False
        try:
            event=json.loads(self.doc,object_pairs_hook=_distinct)
            if not isinstance(event,dict) or not isinstance(event.get("payload"),dict):
                return False
            return (event.get("type")=="response_item" or
                    (event.get("type")=="event_msg" and
                     event["payload"].get("type") in ("item_completed","item_started")))
        except (ValueError,RecursionError):
            return False


def _skippable(data,enabled):
    scan=_OpaqueLine.start(data,enabled)
    return scan is not None and scan.complete()


def _timing(payload,result):
    # Only use timing reported for the same completed turn. A missing
    # duration is not a zero-duration turn, nor is it CPU time.
    duration=payload.get("duration_ms")
    first=payload.get("time_to_first_token_ms")
    if type(duration) is int and 0<=duration<2**63:
        result["duration_ms"]=duration
    if type(first) is int and 0<=first<=result.get("duration_ms",2**63-1):
        result["first_ms"]=first
    ts=payload.get("completed_at")
    if type(ts) is int and 946684800<=ts<4102444800:
        result["completed_at"]=ts


def _terminal_time(event):
    """Native abort events may report only their outer RFC3339 timestamp."""
    stamp=event.get("timestamp")
    if not isinstance(stamp,str) or len(stamp)>64:
        return None
    try:
        date=datetime.fromisoformat(stamp.replace("Z","+00:00"))
        if date.tzinfo is not None:
            ts=int(date.timestamp())
            if 946684800<=ts<4102444800:
                return ts
    except (ValueError,OverflowError,OSError):
        pass
    return None


def _read(path):
    with open(path,"rb") as stream:
        end=stream.seek(0,2)
        start=max(0,end-_LIMIT)
        stream.seek(max(0,start-1))
        partial=start and stream.read(1)!=b"\n"
        data=stream.read(end-start)
    return (data.partition(b"\n")[2] if partial else data),not start


class _Parser:
    """Stateful turn parser shared by bounded tail reads and incremental scans."""
    def __init__(self,head,include_recorded=False):
        self.include_recorded=include_recorded
        self.last=dict.fromkeys(_KEYS,0) if head else None
        self.active=self.baseline=self.final=self.model=None
        self.scoped=False
        self.marks=set()
        self.missing=False
        self.seen=set()
        self.valid=False

    def gap(self):
        """Forget cumulative state after bytes were skipped or a line was too large."""
        self.valid=False
        self.last=self.baseline=self.final=None
        self.active=self.model=None

    def feed(self,line):
        if line is None:
            self.valid=False
            self.last=self.baseline=self.final=None
            return None
        if not line.strip():
            return None
        try:
            event=json.loads(line)
        except (ValueError,RecursionError):
            self.valid=False
            self.last=None
            return None
        if not isinstance(event,dict):
            return None
        p=event.get("payload")
        if not isinstance(p,dict):
            return None
        if event.get("type")=="session_meta" and "account_scoped" in p:
            self.scoped=True
        if event.get("type")=="turn_context" and self.active and p.get("turn_id")==self.active:
            value=p.get("model")
            if isinstance(value,str) and value.strip() and len(value)<=200:
                self.model=value
        if event.get("type")!="event_msg":
            return None
        kind=p.get("type")
        tid=p.get("turn_id")
        if kind=="task_started":
            self.valid=(isinstance(tid,str) and bool(tid) and tid not in self.seen
                        and self.active is None)
            self.active=tid if self.valid else ""
            if self.valid:
                self.seen.add(tid)
            self.marks=set()
            self.missing=False
            self.baseline=self.last
            self.final=self.model=None
        elif kind=="token_count":
            info=p.get("info")
            if info is None:
                return None
            counters=info.get("total_token_usage") if isinstance(info,dict) else None
            if not isinstance(counters,dict) or any(type(counters.get(k)) is not int
                    or not 0<=counters[k]<2**63 for k in _KEYS):
                self.valid=False
                self.last=None
                return None
            current={k:counters[k] for k in _KEYS}
            if self.last and any(current[k]<self.last[k] for k in _KEYS):
                self.valid=False
            if self.active and self.last!=current:
                mark=fingerprint(p.get("rate_limits"))
                if mark:
                    if len(self.marks)<MAX_SIGNATURES or mark in self.marks:
                        self.marks.add(mark)
                    else:
                        self.missing=True
                else:
                    self.missing=True
            self.last=current
            if self.active:
                self.final=current
        elif kind in ("task_complete","turn_aborted"):
            result=None
            status=("aborted" if kind=="turn_aborted" else
                    "failed" if p.get("error") else "completed")
            if ((status=="completed" or self.include_recorded)
                    and self.active and tid==self.active and self.valid
                    and self.baseline is not None and self.final is not None):
                values={k:self.final[k]-self.baseline[k] for k in _KEYS}
                if min(values.values())>=0:
                    _timing(p,values)
                    if self.scoped or self.marks:
                        values["quota_marks"]=[] if self.missing else sorted(self.marks)
                    if self.model:
                        values["model"]=self.model
                    if self.include_recorded:
                        values["usage_status"]=status
                        if "completed_at" not in values:
                            ended=_terminal_time(event)
                            if ended is not None:
                                values["completed_at"]=ended
                    # Statistics must not assign an undated recorded failure
                    # to the day on which it was scanned.
                    if status=="completed" or "completed_at" in values:
                        result=(self.active,values)
            if self.active is not None and tid!=self.active:
                self.last=None
            self.active=self.baseline=self.final=None
            self.valid=False
            return result
        return None


def _events(lines,head,include_recorded=False):
    parser=_Parser(head,include_recorded)
    for line in lines:
        result=parser.feed(line)
        if result:
            yield result


class UsageCursor:
    """Incrementally parse a session file with a strict per-call byte budget."""
    def __init__(self,*,include_recorded=False):
        self.include_recorded=include_recorded
        self.identity=None
        self.offset=0
        self.prefix=b""
        self.anchor=b""
        self.pending=b""
        self.discarding=False
        self.skipped=None
        self.parser=None

    @staticmethod
    def _identity(stat):
        birth=getattr(stat,"st_birthtime_ns",None)
        if birth is None and os.name=="nt":
            birth=getattr(stat,"st_ctime_ns",None)
        return (getattr(stat,"st_dev",0),getattr(stat,"st_ino",0),birth)

    def _reset(self,identity):
        self.identity=identity
        self.offset=0
        self.prefix=self.anchor=self.pending=b""
        self.discarding=False
        self.skipped=None
        self.parser=_Parser(True,self.include_recorded)

    def _consume(self,block):
        data=self.pending+block
        self.pending=b""
        batch={}
        if self.discarding:
            boundary=data.find(b"\n")
            if self.skipped is not None:
                self.skipped.feed(data if boundary<0 else data[:boundary])
                if boundary>=0:
                    if not self.skipped.complete():
                        self.parser.gap()
                    self.skipped=None
            if boundary<0:
                return batch
            data=data[boundary+1:]
            self.discarding=False
        complete,separator,tail=data.rpartition(b"\n")
        if not separator:
            tail=data
            complete=b""
        else:
            for line in complete.split(b"\n"):
                if len(line)>_LIMIT:
                    if not _skippable(line,self.include_recorded):
                        self.parser.gap()
                    continue
                result=self.parser.feed(line)
                if result:
                    batch[result[0]]=result[1]
        if len(tail)>_LIMIT:
            self.skipped=_OpaqueLine.start(tail,self.include_recorded)
            if self.skipped is None:
                self.parser.gap()
            self.discarding=True
        else:
            self.pending=tail
        return batch

    def advance(self,path,budget=_LIMIT):
        """Return (newly completed turns, caught_up) after reading at most 4 MiB of new data."""
        budget=max(1,min(_LIMIT,int(budget)))
        current=os.stat(path)
        identity=self._identity(current)
        if self.parser is None or identity!=self.identity or current.st_size<self.offset:
            self._reset(identity)
        batch={}
        with open(path,"rb") as stream:
            opened=os.fstat(stream.fileno())
            if self._identity(opened)!=identity:
                self._reset(self._identity(opened))
                return batch,False
            if self.offset:
                if self.prefix:
                    stream.seek(0)
                    if stream.read(len(self.prefix))!=self.prefix:
                        self._reset(identity)
                if self.anchor:
                    stream.seek(self.offset-len(self.anchor))
                    if stream.read(len(self.anchor))!=self.anchor:
                        self._reset(identity)
            stream.seek(self.offset)
            block=stream.read(min(budget,max(0,current.st_size-self.offset)))
            if self.offset==0 and block and not self.prefix:
                self.prefix=block[:64]
            self.offset+=len(block)
            if block:
                self.anchor=(self.anchor+block)[-64:]
                batch=self._consume(block)
            after=os.stat(path)
            if self._identity(after)!=identity or after.st_size<self.offset:
                self._reset(self._identity(after))
                return {},False
            caught_up=self.offset>=after.st_size
            if caught_up and self.pending and not self.discarding:
                try:
                    json.loads(self.pending)
                except (ValueError,RecursionError):
                    pass
                else:
                    result=self.parser.feed(self.pending)
                    self.pending=b""
                    if result:
                        batch[result[0]]=result[1]
            if caught_up:
                self.parser.seen.clear()
            return batch,caught_up


def _scan(path):
    data,head=_read(path)
    yield from _events(data.splitlines(),head)


def completed(path,since):
    """A missing baseline or timestamp cannot establish billable work in a period."""
    return {tid:r for tid,r in _scan(path) if r.get("completed_at",-1)>=since}


def _history_lines(stream,end=None,*,include_recorded=False):
    """Yield complete lines while keeping each decompressed line bounded."""
    while end is None or stream.tell()<end:
        remaining=end-stream.tell() if end is not None else _LIMIT+1
        line=stream.readline(min(_LIMIT+1,remaining))
        if not line:
            break
        if line.endswith(b"\n"):
            if len(line)<=_LIMIT:
                yield line
            else:
                yield b"" if _skippable(line,include_recorded) else None
        elif len(line)>_LIMIT:
            skipped=_OpaqueLine.start(line,include_recorded)
            while end is None or stream.tell()<end:
                remaining=end-stream.tell() if end is not None else _LIMIT+1
                chunk=stream.readline(min(_LIMIT+1,remaining))
                if skipped is not None:
                    skipped.feed(chunk)
                if not chunk or chunk.endswith(b"\n"):
                    break
            yield b"" if skipped is not None and skipped.complete() else None
        else:
            break


def _history_result(stream,since,end=None,*,include_recorded=False):
    return {tid:r for tid,r in _events(_history_lines(stream,end,include_recorded=include_recorded),True,include_recorded)
            if r.get("completed_at",-1)>=since}


def _compressed_history(path,since,include_recorded):
    try:
        from compression import zstd
    except ImportError as exc:
        raise OSError("当前 Python 不支持读取 .jsonl.zst 历史文件") from exc
    try:
        with zstd.ZstdFile(path,"rb") as stream:
            return _history_result(stream,since,include_recorded=include_recorded)
    except (zstd.ZstdError,EOFError) as exc:
        raise OSError("压缩历史文件损坏或不完整") from exc


def history(path,since,*,include_recorded=False):
    """Read successful turns, or all measured terminal turns for usage reporting.

    include_recorded changes accounting only, not task completion/receipt semantics.
    """
    if os.fsdecode(os.fspath(path)).lower().endswith(".jsonl.zst"):
        return _compressed_history(path,since,include_recorded)
    with open(path,"rb") as stream:
        end=stream.seek(0,2)
        stream.seek(0)
        return _history_result(stream,since,end,include_recorded=include_recorded)


def delta(path,turn_id):
    if not isinstance(turn_id,str) or not turn_id:
        return None
    try:
        return next((r for tid,r in _scan(path) if tid==turn_id),None)
    except OSError:
        return None
