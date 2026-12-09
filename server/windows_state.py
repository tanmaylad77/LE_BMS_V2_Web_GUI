"""Windows private state. All ACL decisions use SIDs, independent of display language."""
from contextlib import closing
from pathlib import Path
import stat

import ntsecuritycon as rights
import pywintypes
import win32api
import win32con
import win32file
import win32security as security
import winerror


def _user_sid():
    with closing(security.OpenProcessToken(win32api.GetCurrentProcess(), win32con.TOKEN_QUERY)) as token:
        return security.ConvertSidToStringSid(security.GetTokenInformation(token, security.TokenUser)[0])


def _attributes(user, directory=False):
    inherit = 'OICI' if directory else ''
    acl = f'O:{user}D:P(A;{inherit};FA;;;{user})(A;{inherit};FA;;;SY)'
    attributes = pywintypes.SECURITY_ATTRIBUTES()
    attributes.SECURITY_DESCRIPTOR = security.ConvertStringSecurityDescriptorToSecurityDescriptor(acl, 1)
    return attributes


def _descriptor(path):
    return security.GetNamedSecurityInfo(str(path), security.SE_FILE_OBJECT,
                                         security.OWNER_SECURITY_INFORMATION | security.DACL_SECURITY_INFORMATION)


def _check_acl(path, user, *, ancestor=False, directory=False, sidecar=False):
    descriptor = _descriptor(path)
    owner = security.ConvertSidToStringSid(descriptor.GetSecurityDescriptorOwner())
    trusted = {user, 'S-1-5-18', 'S-1-5-32-544'}  # SYSTEM and Administrators
    if ancestor:
        # Windows' system volume and OS directories may belong to TrustedInstaller.
        trusted.add('S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    acl = descriptor.GetSecurityDescriptorDacl()
    # SQLite creates sidecars with the token's default owner, which may be the
    # local Administrators group for an elevated user. Their DACL is still checked.
    owners = trusted if ancestor or sidecar else {user}
    if owner not in owners or acl is None:
        raise ValueError('Private state requires a trusted owner and a restrictive Windows ACL.')
    replace = (rights.DELETE | rights.FILE_DELETE_CHILD | rights.WRITE_DAC | rights.WRITE_OWNER
               | rights.FILE_WRITE_ATTRIBUTES | rights.GENERIC_WRITE | rights.GENERIC_ALL)
    inherit = win32con.OBJECT_INHERIT_ACE | win32con.CONTAINER_INHERIT_ACE
    inheritable_user = False
    for i in range(acl.GetAceCount()):
        header, mask, *fields = acl.GetAce(i)
        kind, flags = header
        if kind == security.ACCESS_DENIED_ACE_TYPE or (ancestor and flags & win32con.INHERIT_ONLY_ACE):
            continue
        if kind != security.ACCESS_ALLOWED_ACE_TYPE:
            raise ValueError('Unsupported Windows ACL on the private state path.')
        sid = security.ConvertSidToStringSid(fields[-1])
        if ancestor and sid == 'S-1-3-4':
            # OWNER RIGHTS applies to the object's current owner. Python 3.13
            # uses it for mkdir(0o700). The owner was validated above.
            sid = owner
        if sid == user and flags & inherit == inherit and mask & rights.FILE_ALL_ACCESS == rights.FILE_ALL_ACCESS:
            inheritable_user = True
        if sid not in trusted and (not ancestor or mask & replace):
            raise ValueError('Unsafe Windows ACL on private state or its parent.')
    if directory:
        control, _ = descriptor.GetSecurityDescriptorControl()
        if not control & security.SE_DACL_PROTECTED or not inheritable_user:
            raise ValueError('Private state requires a protected ACL inheritable by its files.')


def _check_entry(path, directory):
    info = path.lstat()
    if info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError('Private state cannot use a reparse point.')
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError('Private state requires a directory.')
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError('Private state files must be regular files with one link.')


def prepare(directory: Path, database: Path):
    user = _user_sid()
    if directory.drive.startswith('\\\\') or win32file.GetDriveType(directory.anchor) != win32con.DRIVE_FIXED:
        raise ValueError('Windows private state requires a local fixed disk.')
    # Validate existing ancestors from the volume root before using their children.
    # An ancestor may permit reads or creation of new entries, but never replacement.
    for parent in reversed(directory.parents):
        if not parent.exists():
            parent.mkdir(exist_ok=True)
        _check_entry(parent, directory=True)
        _check_acl(parent, user, ancestor=True)
    try:
        win32file.CreateDirectory(str(directory), _attributes(user, directory=True))
    except pywintypes.error as exc:
        if exc.winerror != winerror.ERROR_ALREADY_EXISTS:
            raise
    _check_entry(directory, directory=True)
    _check_acl(directory, user, directory=True)

    # Create persistent files with explicit ownership (also for elevated accounts).
    # Validate pre-existing objects before SQLite or the lock code opens either.
    for path in (database, directory / 'service.lock'):
        try:
            file = win32file.CreateFile(str(path), win32con.GENERIC_WRITE,
                                        win32con.FILE_SHARE_READ | win32con.FILE_SHARE_WRITE,
                                        _attributes(user), win32con.CREATE_NEW,
                                        win32con.FILE_ATTRIBUTE_NORMAL, None)
            file.Close()
        except pywintypes.error as exc:
            if exc.winerror != winerror.ERROR_FILE_EXISTS:
                raise
        _check_entry(path, directory=False)
        _check_acl(path, user)
    for suffix in ('-journal', '-wal', '-shm'):
        path = database.with_name(database.name + suffix)
        try:
            _check_entry(path, directory=False)
            _check_acl(path, user, sidecar=True)
        except FileNotFoundError:
            pass
        except pywintypes.error as exc:
            # The SQLite writer may unlink its journal between lstat and GetNamedSecurityInfo.
            if exc.winerror != winerror.ERROR_FILE_NOT_FOUND:
                raise
