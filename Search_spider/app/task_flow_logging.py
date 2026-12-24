"""Private complete task-flow events. No database or application startup imports.

Transport bytes live inside JSONL events, never in separate packet files.
Credential redaction is explicit; hashes distinguish original and saved bytes.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid

from .audit_exchange_logging import _Redactor, _headers, _json_redact, _multipart, _url
from .performance_logging import _file_lock, _safe_directory, REQUEST_ID

DEFAULT_DIRECTORY = Path(__file__).resolve().parents[2] / 'logs' / 'task-flow'
RETENTION = timedelta(hours=168)
CONTEXT = ContextVar('uic_task_flow', default=None)
_NAMES = re.compile(r'^uic-task-flow-(\d{8}T\d{12}Z)-\d+-[a-f0-9]{12}-\d+\.jsonl$')
_IDS = ('client_request_id','submission_id','task_id','view_id','uic_task_id',
        'module_code','schedule_id','run_id','delivery_id','institution_id','institution_name')
_process_lock = threading.RLock()
_sink = None


def utc_now():
    return datetime.now(timezone.utc)


def _utc(value):
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _scrub_object(value,redactor):
    if isinstance(value,dict):
        return {redactor.text(str(k)):('[REDACTED]' if re.fullmatch(r'(?i)(?:authorization|proxy-authorization|cookie|set-cookie|password|passwd|secret|api[-_]?key|(?:[a-z0-9]+[-_])*token)',str(k)) else _scrub_object(v,redactor)) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [_scrub_object(x,redactor) for x in value]
    if isinstance(value,str):return redactor.text(value)
    if value is None or isinstance(value,(bool,int,float)):return value
    return {'unlogged_type':type(value).__name__}


def _safe_object(value):
    return _scrub_object(value,_Redactor([]))


def _known_redactor(arguments):
    values=[]
    def collect(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if isinstance(key,str) and re.fullmatch(r'(?i)(?:token|password|passwd|secret|api_key|authorization|cookie|.*_token)',key) and isinstance(item,str) and item:values.append(item)
                elif isinstance(item,(dict,list)):collect(item)
        elif isinstance(value,list):
            for item in value:collect(item)
    for key in ('payload','realtime_payload'):collect(arguments.get(key))
    service=arguments.get('self')
    for name in ('token','_token'):
        value=getattr(service,name,None)
        if isinstance(value,str) and value:values.append(value)
    collect(getattr(service,'module_configs',None))
    return _Redactor(values)


@contextmanager
def _locked_directory(directory, *, create=False):
    root=_safe_directory(directory,create=create)
    if os.name!='nt':os.chmod(root,0o700)
    directory_fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW) if os.name!='nt' else None
    lock_fd=None
    try:
        lock_fd=os.open('.flow.lock' if directory_fd is not None else root/'.flow.lock',
            os.O_RDWR|os.O_CREAT|getattr(os,'O_NOFOLLOW',0),0o600,dir_fd=directory_fd)
        info=os.fstat(lock_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:raise ValueError('unsafe flow lock')
        if info.st_size==0:os.write(lock_fd,b'0')
        with _process_lock,_file_lock(lock_fd):
            yield root,directory_fd
    finally:
        if lock_fd is not None:os.close(lock_fd)
        if directory_fd is not None:os.close(directory_fd)


class FlowLog:
    def __init__(self,directory=None,*,clock=utc_now,max_bytes=64*1024*1024):
        self.directory=Path(directory or os.getenv('UIC_TASK_FLOW_LOG_DIR') or DEFAULT_DIRECTORY)
        self.clock=clock;self.max_bytes=max(1,int(max_bytes))
        self.instance=uuid.uuid4().hex[:12];self.bucket=None;self.part=0

    def emit(self,record):
        now=_utc(self.clock())
        value={**record,'timestamp':now.isoformat(timespec='microseconds'),
               'timestamp_beijing':now.astimezone(timezone(timedelta(hours=8))).isoformat(timespec='microseconds'),
               'format_version':1,'pid':os.getpid()}
        line=(json.dumps(value,ensure_ascii=False,separators=(',',':'))+'\n').encode('utf-8')
        with _locked_directory(self.directory,create=True) as (root,dir_fd):
            bucket=now.replace(minute=0,second=0,microsecond=0).strftime('%Y%m%dT%H%M%S%fZ')
            if bucket!=self.bucket:self.bucket,self.part=bucket,0
            while True:
                name=f'uic-task-flow-{bucket}-{os.getpid()}-{self.instance}-{self.part}.jsonl'
                fd=os.open(name if dir_fd is not None else root/name,
                    os.O_WRONLY|os.O_APPEND|os.O_CREAT|getattr(os,'O_NOFOLLOW',0),0o600,dir_fd=dir_fd)
                try:
                    info=os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:raise ValueError('unsafe flow file')
                    if info.st_size and info.st_size+len(line)>self.max_bytes:
                        self.part+=1;continue
                    remaining=memoryview(line)
                    while remaining:
                        count=os.write(fd,remaining)
                        if count<=0:raise OSError('short flow write')
                        remaining=remaining[count:]
                    os.fsync(fd)
                    return
                finally:os.close(fd)


def default_sink():
    global _sink
    with _process_lock:
        directory=Path(os.getenv('UIC_TASK_FLOW_LOG_DIR') or DEFAULT_DIRECTORY)
        if _sink is None or _sink.directory!=directory:_sink=FlowLog(directory)
        return _sink


def emit(record,*,sink=None):
    try:
        (sink or default_sink()).emit(record)
    except Exception as exc:
        # Do not allow disk/logger failures to change dispatch or expose payloads.
        try:logging.getLogger(__name__).error('uic_task_flow_write_failed error_type=%s',type(exc).__name__)
        except Exception:pass


async def _log_call(function,*args,**kwargs):
    try:return await asyncio.to_thread(function,*args,**kwargs)
    except Exception as exc:
        try:logging.getLogger(__name__).error('uic_task_flow_schedule_failed error_type=%s',type(exc).__name__)
        except Exception:pass
        return None


async def flow_event(record):
    await _log_call(emit,record)


def _identity(value):
    if isinstance(value,(tuple,list)):
        result={}
        for item in value:result.update(_identity(item))
        return result
    if not isinstance(value,dict):return {}
    result={k:value[k] for k in _IDS if isinstance(value.get(k),(str,int))}
    for key in ('submission','task','data','payload','realtime_payload','audit_context','task_context'):
        nested=value.get(key)
        if isinstance(nested,dict):result.update(_identity(nested))
    if isinstance(value.get('payload_json'),str):
        try:result.update(_identity(json.loads(value['payload_json'])))
        except (ValueError,TypeError):pass
    return result


def _context(arguments):
    result=dict(CONTEXT.get() or {})
    for key in ('row','payload','realtime_payload','audit_context','task_context'):
        result.update(_identity(arguments.get(key)))
    result.update({k:v for k,v in arguments.items() if k in _IDS and isinstance(v,(str,int))})
    result.setdefault('request_id',REQUEST_ID.get() or '')
    if not result.get('flow_id'):
        result['flow_id']=next((str(result[k]) for k in ('run_id','client_request_id','submission_id','task_id') if result.get(k)),uuid.uuid4().hex)
    return result


async def link_flow(*,sink=None,**fields):
    context=CONTEXT.get()
    if context is None:return
    previous=context.get('flow_id')
    context.update(_identity(fields))
    context['flow_id']=next((str(context[k]) for k in ('run_id','client_request_id','submission_id','task_id') if context.get(k)),previous)
    await _log_call(emit,{**context,'event':'flow_link','previous_flow_id':previous},sink=sink)


def _outcome(value):
    if isinstance(value,(tuple,list)):
        return next((_outcome(x) for x in value if isinstance(x,dict)),{'outcome':'completed'})
    if not isinstance(value,dict):return {'outcome':'completed'}
    if 'accepted' in value:
        if value['accepted'] is True:return {'outcome':'accepted','audit_delivered':True}
        if not value.get('attempted'):return {'outcome':'not_attempted','audit_delivered':False}
        if value.get('reason') in {'timeout','unavailable','invalid_response'} or (isinstance(value.get('status'),int) and value['status']>=500):
            return {'outcome':'unknown','audit_delivered':None}
        return {'outcome':'rejected','audit_delivered':False}
    submission=value.get('submission') if isinstance(value.get('submission'),dict) else value
    if submission.get('state') in {'pending','dispatching','outcome_unknown','needs_attention'}:
        return {'outcome':submission['state'],'task_created':None}
    if submission.get('state')=='rejected':return {'outcome':'rejected','task_created':False}
    if submission.get('state')=='confirmed' or all(submission.get(k) for k in ('task_id','view_id')):
        return {'outcome':'confirmed','task_created':True}
    return {'outcome':'completed'}


def _exception(exc):
    trusted=getattr(exc,'trusted_business_rejection',False)
    uncertain=bool(getattr(exc,'outcome_unknown',False)) or isinstance(exc,(TimeoutError,OSError))
    return {'outcome':'unknown' if uncertain and not trusted else 'error',
            'error_type':type(exc).__name__,'error_code':getattr(exc,'code',None),
            'error_message':str(getattr(exc,'message',None) or exc),'http_status':getattr(exc,'status',None)}


def trace_step(step,*,sink=None):
    """Observe existing async methods without changing their result/exception."""
    def decorate(function):
        signature=inspect.signature(function)
        @functools.wraps(function)
        async def wrapped(*args,**kwargs):
            arguments=signature.bind(*args,**kwargs).arguments
            context=_context(arguments);token=CONTEXT.set(context);started=time.monotonic();step_id=uuid.uuid4().hex
            redactor=_known_redactor(arguments)
            scrub=lambda v:_scrub_object(v,redactor)
            inputs={k:arguments[k] for k in ('payload','realtime_payload','audit_context','state','message','error_code') if k in arguments}
            actor=arguments.get('actor') or arguments.get('actual_actor')
            if isinstance(actor,dict):inputs['actor']={k:actor.get(k) for k in ('user_id','username','kind')}
            try:
                await _log_call(emit,{**scrub(context),'event':'step_started','step':step,'step_id':step_id,'input':scrub(inputs)},sink=sink)
                try:result=await function(*args,**kwargs)
                except BaseException as exc:
                    await _log_call(emit,{**scrub(context),'event':'step_error','step':step,'step_id':step_id,
                        'duration_ms':round((time.monotonic()-started)*1000,3),**scrub(_exception(exc))},sink=sink)
                    raise
                context.update(_identity(result))
                await _log_call(emit,{**scrub(context),'event':'step_finished','step':step,'step_id':step_id,
                    'duration_ms':round((time.monotonic()-started)*1000,3),**_outcome(result),
                    'result':scrub(result)},sink=sink)
                return result
            finally:CONTEXT.reset(token)
        return wrapped
    return decorate


def trace_sync_step(step):
    def decorate(function):
        signature=inspect.signature(function)
        @functools.wraps(function)
        def wrapped(*args,**kwargs):
            arguments=signature.bind(*args,**kwargs).arguments
            context=_context(arguments);token=CONTEXT.set(context);started=time.monotonic();step_id=uuid.uuid4().hex
            emit({**context,'event':'step_started','step':step,'step_id':step_id})
            try:
                result=function(*args,**kwargs);context.update(_identity(result))
                emit({**context,'event':'step_finished','step':step,'step_id':step_id,
                    'duration_ms':round((time.monotonic()-started)*1000,3),'result':_safe_object(result),**_outcome(result)})
                return result
            except BaseException as exc:
                emit({**context,'event':'step_error','step':step,'step_id':step_id,
                    'duration_ms':round((time.monotonic()-started)*1000,3),**_safe_object(_exception(exc))})
                raise
            finally:CONTEXT.reset(token)
        return wrapped
    return decorate


def _body(raw,content_type,redactor):
    if content_type.lower().startswith('multipart/'):
        saved,_=_multipart(raw,content_type,redact=True,text_redactor=redactor.text)
        redacted=saved!=raw
    else:saved,redacted=redactor.scrub(raw,content_type)
    result={'raw_base64':base64.b64encode(saved).decode('ascii'),'original_bytes':len(raw),
            'saved_bytes':len(saved),'original_sha256':hashlib.sha256(raw).hexdigest(),
            'saved_sha256':hashlib.sha256(saved).hexdigest(),'redacted':redacted,'content_type':content_type}
    if content_type.lower().startswith('multipart/'):
        _,value=_multipart(saved,content_type)
        if value:result['json']=value
        match=re.search(r'boundary=(?:"([^"]+)"|([^;\s]+))',content_type,re.I)
        attachments=[]
        if match:
            for part in saved.split(b'--'+(match.group(1) or match.group(2)).encode()):
                head,sep,data=part.partition(b'\r\n\r\n')
                if not sep:continue
                field=re.search(br'\bname="([^"]+)"',head,re.I)
                if field and field.group(1)!=b'payload':
                    data=data[:-2] if data.endswith(b'\r\n') else data
                    attachments.append({'file_part':field.group(1).decode(errors='replace'),
                        'bytes':len(data),'sha256':hashlib.sha256(data).hexdigest()})
        result['attachments']=attachments
    else:
        try:result['json']=json.loads(saved)
        except (ValueError,UnicodeError):
            try:result['text']=saved.decode('utf-8')
            except UnicodeError:pass
    return result


class FlowExchangeLogger:
    def __init__(self,*,sink=None,stage='audit'):
        self.sink=sink;self.stage=stage

    def begin(self,*,method,url,headers,body,secrets):
        return _Exchange(self,method,url,headers,body,secrets)


def trace_task_endpoint(function):
    @functools.wraps(function)
    async def wrapped(request):
        started=time.monotonic();token=None;entry=None
        try:
            raw=await request.read()
            try:value=json.loads(raw)
            except (ValueError,UnicodeError):value={}
            token=CONTEXT.set(_context({'payload':value}))
            entry=await _log_call(FlowExchangeLogger(stage='uic').begin,method=request.method,url=request.path,
                headers={'Content-Type':request.content_type},body=raw,secrets=[])
            response=await function(request)
            if entry is not None:
                await _log_call(entry.finish,status=response.status,headers=dict(response.headers),
                    body=response.body,elapsed_seconds=time.monotonic()-started)
            return response
        except BaseException as exc:
            if entry is not None:
                await _log_call(entry.finish,error_type=type(exc).__name__,elapsed_seconds=time.monotonic()-started)
            else:await _log_call(emit,{'event':'task_input_error',**_safe_object(_exception(exc))})
            raise
        finally:
            if token is not None:CONTEXT.reset(token)
    return wrapped


async def record_delivery_failure(row,exc):
    await _log_call(emit,{**_context({'row':row}),'event':'delivery_attempt_failed',
        'attempt_number':int(row.get('attempt_count') or 0)+1,
        'delivery_kind':row.get('delivery_kind'),**_safe_object(_exception(exc))})


class _Exchange:
    def __init__(self,logger,method,url,headers,body,secrets):
        self.logger=logger;self.redactor=_Redactor(secrets);self.created_at=utc_now().isoformat()
        self.context=_context({});self.exchange_id=uuid.uuid4().hex;self.url=_url(url)
        self.method=method
        try:
            values=_headers(headers);capture=_body(body,values.get('content-type',''),self.redactor)
            self.context.update(_identity(capture.get('json')))
            if capture.get('json') and not CONTEXT.get():self.context.update(_context(capture['json']))
            emit({**self.context,'event':'http_request','stage':logger.stage,'exchange_id':self.exchange_id,
                'method':method,'url':self.url,'headers':values,'body':capture},sink=logger.sink)
        except Exception as exc:
            emit({**self.context,'event':'capture_error','stage':logger.stage,'error_type':type(exc).__name__},sink=logger.sink)

    def finish(self,*,status=None,headers=None,body=None,elapsed_seconds=0,error_type=None,truncated=False):
        try:
            values=_headers(headers);capture=_body(body,values.get('content-type',''),self.redactor) if body is not None else None
            value=(capture or {}).get('json');api_success=value.get('success') if isinstance(value,dict) else None
            context=dict(self.context);context.update(_identity(value))
            record={**context,'event':'http_response' if not error_type else 'http_error','stage':self.logger.stage,
                'exchange_id':self.exchange_id,'method':self.method,'url':self.url,'http_status':status,
                'http_success':200<=status<300 if status is not None else None,'api_success':api_success,
                'duration_ms':round(float(elapsed_seconds)*1000,3),'error_type':error_type,
                'response_truncated':bool(truncated),'headers':values,
                'outcome':'unknown' if error_type or api_success is None or (status is not None and status>=500) else 'accepted' if 200<=status<300 and api_success is True else 'rejected'}
            if capture is not None:record['body']=capture
            if self.logger.stage=='collection':
                data=value.get('data') if isinstance(value,dict) and isinstance(value.get('data'),dict) else {}
                confirmed=api_success is True and status is not None and 200<=status<300 and all(data.get(k) for k in ('task_id','view_id'))
                record['task_created']=True if confirmed else False if api_success is False and status is not None and 400<=status<500 and status not in (404,429) else None
            emit(record,sink=self.logger.sink)
        except Exception as exc:
            emit({**self.context,'event':'capture_error','stage':self.logger.stage,'error_type':type(exc).__name__},sink=self.logger.sink)


def cleanup_flow_logs(directory,*,now=None):
    root=_safe_directory(directory)
    result={'expired_records':0,'removed_files':0,'rewritten_files':0,'skipped':0,'errors':0}
    if not root.exists():return result
    cutoff=_utc(now or utc_now())-RETENTION
    with _locked_directory(root) as (root,dir_fd):
        for name in os.listdir(dir_fd if dir_fd is not None else root):
            match=_NAMES.fullmatch(name)
            if not match:continue
            try:bucket=datetime.strptime(match.group(1),'%Y%m%dT%H%M%S%fZ').replace(tzinfo=timezone.utc)
            except ValueError:result['skipped']+=1;continue
            # The writer shards by each record's UTC hour. Only the expiry
            # boundary hour needs line filtering; never rescan all seven days.
            if bucket>=cutoff:continue
            fd=None;temp=None
            try:
                info=os.stat(name,dir_fd=dir_fd,follow_symlinks=False) if dir_fd is not None else (root/name).lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:
                    result['skipped']+=1;continue
                fd=os.open(name if dir_fd is not None else root/name,os.O_RDONLY|getattr(os,'O_NOFOLLOW',0),dir_fd=dir_fd)
                opened=os.fstat(fd)
                if (info.st_dev,info.st_ino)!=(opened.st_dev,opened.st_ino):
                    result['skipped']+=1;continue
                kept=[];expired=0
                with os.fdopen(fd,'rb') as stream:
                    fd=None
                    for line in stream:
                        try:
                            value=json.loads(line);when=_utc(datetime.fromisoformat(value['timestamp']))
                            if when<cutoff:expired+=1;continue
                        except (ValueError,KeyError,TypeError,UnicodeError):pass
                        kept.append(line)
                if not expired:continue
                if kept:
                    temp='.retention-'+uuid.uuid4().hex+'.tmp'
                    temp_fd=os.open(temp if dir_fd is not None else root/temp,
                        os.O_WRONLY|os.O_CREAT|os.O_EXCL|getattr(os,'O_NOFOLLOW',0),0o600,dir_fd=dir_fd)
                    with os.fdopen(temp_fd,'wb') as stream:
                        stream.writelines(kept);stream.flush();os.fsync(stream.fileno())
                    if dir_fd is not None:os.replace(temp,name,src_dir_fd=dir_fd,dst_dir_fd=dir_fd)
                    else:os.replace(root/temp,root/name)
                    temp=None;result['rewritten_files']+=1
                else:
                    os.unlink(name,dir_fd=dir_fd) if dir_fd is not None else (root/name).unlink()
                    result['removed_files']+=1
                result['expired_records']+=expired
            except (OSError,ValueError):result['errors']+=1
            finally:
                if fd is not None:os.close(fd)
                if temp is not None:
                    try:os.unlink(temp,dir_fd=dir_fd) if dir_fd is not None else (root/temp).unlink()
                    except OSError:pass
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='Prune ReconFlow flow events older than exactly 168 hours')
    parser.add_argument('--directory',default=str(os.getenv('UIC_TASK_FLOW_LOG_DIR') or DEFAULT_DIRECTORY))
    options=parser.parse_args(argv)
    try:result=cleanup_flow_logs(options.directory)
    except (OSError,ValueError) as exc:result={'errors':1,'error_type':type(exc).__name__}
    print(json.dumps(result,sort_keys=True))
    return 1 if result['errors'] else 0


if __name__=='__main__':raise SystemExit(main())
