"""Fixed isolated run bootstrap, before any repository/runtime module import."""

from .validator_boot import BOOT


# Verifies the protected pin named by `transaction['pin']` under `base` from captured bytes and
# installs the closed loader over exactly those bytes. Shared by the one-shot run child and the
# resident service (#27), so both trust the same verification text.
PIN_VERIFY = r"""pin=transaction['pin'];root=base/'pins'/pin['pin_identity']
raw,state=_read(root/'manifest.json')
if state['mode']!=0o600 or _hash(raw)!=pin['pin_manifest_digest']:raise ValueError('protected pin manifest changed')
manifest=json.loads(raw)
if manifest['pin_identity']!=pin['pin_identity'] or _hash(_json({k:v for k,v in manifest.items() if k!='pin_identity'}))!=pin['pin_identity']:raise ValueError('protected pin identity differs')
files=manifest['complete_file_manifest'];payload=root/'payload';captured={};actual=set()
for path in root.rglob('*'):
    if path.is_symlink():raise ValueError('runtime pin symlink')
    if path.is_file():actual.add(path.relative_to(root).as_posix())
    elif not path.is_dir():raise ValueError('runtime pin special member')
if actual!={'manifest.json'}|{'payload/'+name for name in files}:raise ValueError('runtime pin membership changed')
for name,item in files.items():
    relative=Path(name)
    if relative.is_absolute() or '..' in relative.parts or relative.as_posix()!=name:raise ValueError('unsafe pin member')
    content,state=_read(payload/relative)
    if state!={k:item[k] for k in ('sha256','mode')}:raise ValueError('runtime pin member changed')
    captured[name]=content
platform=transaction['platform'];prefix=platform+'/skills/al/scripts/'
modules={Path(name).stem:name for name in files if name.startswith(prefix) and name.endswith('.py') and '/' not in name[len(prefix):]}
context={'snapshot':str(payload),'origin':{'platforms':{platform:{'modules':modules}}},'bytes':captured}
filename=str(payload/'installer/validator_loader.py')
namespace={'__name__':'_pin_closed_loader','__file__':filename}
exec(compile(captured['installer/validator_loader.py'],filename,'exec'),namespace)
loader=namespace['install_closed_loader'](context,platform,installers=True)
"""

CHILD = (
    BOOT
    + r"""
request=REQUEST
transaction=request['transaction']
base=Path(request['storage'])
run_context=types.ModuleType('_al_run_pin_context');run_context.transaction=transaction;run_context.storage=str(base)
run_context.readonly=bool(request.get('existing_run'))
sys.modules['_al_run_pin_context']=run_context
"""
    + PIN_VERIFY
    + r"""from installer.runtime_pin import verify_pin
from installer.runtime_pin_transaction import subject,read_state,commit_run_binding,coordinated,read,validate
from installer.interpreter_execution import validate_live
from installer.execution_process import observe
# A pin that carries the verification cache (#36) skips only an unchanged payload re-hash;
# its bytes were hashed against the manifest above. Older pins verify in full.
if 'installer/runtime_pin_cache.py' in captured:
    from installer.runtime_pin_cache import verify_pin_cached
    verified=verify_pin_cached(base/'pins',pin,captured=captured,write=False)
else:verified=verify_pin(base/'pins',pin)
if verified['bytes']!=captured:raise ValueError('runtime pin moved before import')
# Pins that predate sealed retry control (#168) still run their own commands; they cannot take
# part in a sealed exchange, so one that is offered is refused rather than silently dropped.
if 'installer/runtime_retry_control.py' in captured:
    from installer.runtime_retry_control import activate,complete
else:
    if os.environ.get('HARNESS_RETRY_CONTROL_FD') is not None:raise ValueError('sealed control requires a pinned runtime that carries it')
    activate=lambda stage,**kwargs:None;complete=lambda exit_code=0:None
activate('pin',repository=transaction['repository_identity']['root'],platform=platform,session=transaction['session_id'],argv=request['argv'],pin=pin['pin_identity'])
value=subject(transaction['repository_identity']['root'],platform,transaction['session_id'])
if request.get('prepared_start'):
    from installer.runtime_successor_channel import InitializationClient,fingerprint
    prepared=request['prepared_start']
    if set(prepared)!={'descriptor','attempt_nonce','preparation_sha256'}:raise ValueError('invalid prepared bootstrap')
    client=InitializationClient(prepared['descriptor'],prepared['attempt_nonce'],prepared['preparation_sha256'])
    result=client.request('validate-start',{'transaction_sha256':fingerprint(transaction)})
    if set(result)!={'transaction','argv','lineage_ref','authorized_start_binding'} or result['transaction']!=transaction or result['argv']!=request['argv'] or request['argv'][0]!='start':raise ValueError('prepared start identity differs')
    run_context.initialization_client=client;run_context.prepared_start=result
else:
    # The launcher has already required ordinary authority with its own code; a pin that
    # predates successor runs repeats the check only when it carries it (#168).
    if 'installer/runtime_successor_store.py' in captured:
        from installer.runtime_successor_store import require_ordinary_authority
        require_ordinary_authority(value)
    with coordinated(value) as path:
        if read(path)!=transaction:raise ValueError('protected run transaction changed')
validate(transaction,value)
validate_live(manifest['interpreter_execution_identity'],manifest['interpreter'],observe(os.getpid()))
try:old=read_state(transaction)
except (ValueError,OSError) as exc:raise SystemExit("alctl: run state read refused: "+str(exc)) from None
if run_context.readonly and (transaction['status']!='ACTIVE' or old is None):raise ValueError('existing-run requires matching ACTIVE state')
if transaction['status']=='ACTIVE' and old is None:raise ValueError('active runtime state missing')
if request.get('prepared_start') and old is not None:raise ValueError('prepared bootstrap cannot overwrite published state')
if transaction['status']=='RESERVED' and old is not None:
    try:commit_run_binding(transaction)
    except (ValueError,OSError) as exc:raise SystemExit("alctl: run binding recovery refused: "+str(exc)) from None
    transaction=dict(transaction,status='ACTIVE');run_context.transaction=transaction
    if request['argv'][0]=='start':
        print('AL start recovered exact published run '+transaction['session_id'])
        raise SystemExit(0)
elif request['argv'][0]!='start' and old is None:raise ValueError('runtime start transaction has not published state')
import al_runtime_resources
resources={};identities={}
for logical,name in manifest['resource_map'].items():
    key=logical[len('scripts/'):] if logical.startswith('scripts/') else logical
    resources[key]=captured[name];identities[key]=str(payload/name)
al_runtime_resources._bind_verified_context({'identities':identities,'bytes':resources,'platform':platform,'closure_digest':manifest['closure_digest'],'origin_digest':manifest['pin_identity']})
import al_state
# A Claude conversation's implicit command keeps al_state's native selection and pointer path.
explicit=[] if request.get('native_implicit') else ['--session',transaction['session_id']]
sys.argv=[str(payload/prefix/'al_state.py'),*explicit,*request['argv']]
control_exit=None
import contextlib, io
step_output=io.StringIO() if request['argv'][:1]==['step'] else None
try:
    with contextlib.redirect_stdout(step_output) if step_output is not None else contextlib.nullcontext():
        al_state.main()
except SystemExit as exit:
    control_exit=exit
transaction=run_context.transaction
try:
    if run_context.readonly:
        with coordinated(value) as path:
            if read(path)!=request['transaction']:raise ValueError('existing-run protected binding changed')
        if read_state(transaction) is None:raise ValueError('existing-run state disappeared')
    elif not request.get('prepared_start') and read_state(transaction) is not None:commit_run_binding(transaction)
except (ValueError,OSError) as exc:
    raise SystemExit('alctl: run binding verification refused: '+str(exc)) from None
complete(control_exit.code if control_exit is not None and isinstance(control_exit.code,int) else 0)
if step_output is not None:sys.stdout.write(step_output.getvalue())
if control_exit is not None:raise control_exit
"""
)


def program(request):
    return CHILD.replace("request=REQUEST", "request=" + repr(request), 1)
