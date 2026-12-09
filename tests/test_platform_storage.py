import os
import stat
import subprocess
import sys

import pytest

from server.security import AuthStore, Settings
from server.service_lock import service_lock


def test_native_service_lock_contends_between_processes_and_releases(tmp_path):
    directory = tmp_path / 'state'
    store = AuthStore(Settings(directory))
    store.initialize()
    contender = [sys.executable, '-c', '''
import sys
from pathlib import Path
from server.service_lock import service_lock
try:
    with service_lock(Path(sys.argv[1])):
        pass
except RuntimeError as exc:
    assert "already owned" in str(exc)
    sys.exit(7)
''', str(directory)]
    with service_lock(directory):
        assert subprocess.run(contender, timeout=10).returncode == 7
        store.initialize()  # Local account management still works during service ownership.
    assert subprocess.run(contender, timeout=10).returncode == 0


@pytest.mark.skipif(os.name == 'nt', reason='POSIX permissions')
def test_posix_owner_modes_and_database_symlink(tmp_path):
    store = AuthStore(Settings(tmp_path / 'state'))
    store.initialize()
    assert stat.S_IMODE(store.path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    store.path.unlink()
    store.path.symlink_to(tmp_path / 'elsewhere')
    with pytest.raises(ValueError, match='symlink'):
        store.initialize()
    assert not (tmp_path / 'elsewhere').exists()


@pytest.mark.skipif(os.name != 'nt', reason='Windows ACLs')
@pytest.mark.parametrize(('owner', 'additional_grant', 'accepted'), [
    ('BA', '', True),
    ('S-1-5-21-1-2-3-1001', '', True),
    ('S-1-5-21-1-2-3-1002', '', False),
    ('BA', '(A;OICI;FA;;;WD)', False),
])
def test_windows_ancestor_owner_rights(monkeypatch, tmp_path, owner, additional_grant, accepted):
    import win32security as security
    from server import windows_state

    user = 'S-1-5-21-1-2-3-1001'
    acl = f'O:{owner}D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA){additional_grant}'
    descriptor = security.ConvertStringSecurityDescriptorToSecurityDescriptor(acl, 1)
    monkeypatch.setattr(windows_state, '_descriptor', lambda path: descriptor)
    if accepted:
        windows_state._check_acl(tmp_path, user, ancestor=True)
    else:
        with pytest.raises(ValueError, match='trusted owner|Unsafe Windows ACL'):
            windows_state._check_acl(tmp_path, user, ancestor=True)


@pytest.mark.skipif(os.name != 'nt', reason='Windows ACLs')
@pytest.mark.parametrize('filename', ['access.sqlite3', 'service.lock', 'access.sqlite3-journal'])
def test_windows_state_rejects_broad_acl_before_using_database(tmp_path, filename):
    import win32security as security
    from server.windows_state import _descriptor

    store = AuthStore(Settings(tmp_path / 'state'))
    store.initialize()
    for path in (store.path.parent, store.path, store.path.parent / 'service.lock'):
        acl = _descriptor(path).GetSecurityDescriptorDacl()
        principals = {security.ConvertSidToStringSid(acl.GetAce(i)[-1]) for i in range(acl.GetAceCount())}
        assert principals == {'S-1-5-18', security.ConvertSidToStringSid(_descriptor(path).GetSecurityDescriptorOwner())}
    target = store.path.parent / filename
    target.touch(exist_ok=True)
    acl = _descriptor(target).GetSecurityDescriptorDacl()
    acl.AddAccessAllowedAce(security.ACL_REVISION, 1, security.ConvertStringSidToSid('S-1-1-0'))
    security.SetNamedSecurityInfo(str(target), security.SE_FILE_OBJECT,
                                  security.DACL_SECURITY_INFORMATION, None, None, acl, None)
    with pytest.raises(ValueError, match='Unsafe Windows ACL'):
        store.initialize()


@pytest.mark.skipif(os.name != 'nt', reason='Windows reparse points')
def test_windows_state_rejects_junction_before_creating_database(tmp_path):
    target, alias = tmp_path / 'target', tmp_path / 'alias'
    target.mkdir()
    # A junction is a reparse point and can be created without symlink privileges.
    subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(alias), str(target)], check=True)
    try:
        with pytest.raises(ValueError, match='reparse point'):
            AuthStore(Settings(alias / 'state')).initialize()
        assert not (target / 'state').exists()
    finally:
        alias.rmdir()


@pytest.mark.skipif(os.name != 'nt', reason='Windows hard links')
def test_windows_state_rejects_existing_database_hardlink(tmp_path):
    store = AuthStore(Settings(tmp_path / 'state'))
    store.initialize()
    os.link(store.path, tmp_path / 'alias.sqlite3')
    with pytest.raises(ValueError, match='one link'):
        store.initialize()
