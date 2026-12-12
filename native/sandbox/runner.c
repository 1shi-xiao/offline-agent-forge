/* Inner Harness Windows write-restriction runner (Win7 SP1 x64 baseline).
 * Token/ACL design adapted from DeepSeek harness d743267 (MIT).
 * See LICENSE.deepseek and README.md for the deliberately partial boundary.
 */
#define _WIN32_WINNT 0x0601
#ifndef UNICODE
#define UNICODE
#endif
#define _UNICODE
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>

#define GRANT_MASK ((FILE_GENERIC_WRITE | DELETE | FILE_DELETE_CHILD) & ~READ_CONTROL)
static const char *stage = "arguments";
static DWORD failure = 0;
static int acl_changed = 0;
static int owner_grants = 0;
static int default_owner_roots = 0;
static BOOL check(BOOL ok) { if (!ok && !failure) failure = GetLastError(); return ok; }
static BOOL codecheck(DWORD rc) { if (rc && !failure) failure = rc; return rc == ERROR_SUCCESS; }

static void *token_info(HANDLE token, TOKEN_INFORMATION_CLASS kind) {
    DWORD size = 0; void *data;
    GetTokenInformation(token, kind, NULL, 0, &size);
    if (!size) { check(FALSE); return NULL; }
    data = calloc(1, size);
    if (!data) { failure = ERROR_NOT_ENOUGH_MEMORY; return NULL; }
    if (!check(GetTokenInformation(token, kind, data, size, &size))) { free(data); return NULL; }
    return data;
}

static BOOL safe_path(const wchar_t *path, BOOL tree) {
    wchar_t copy[MAX_PATH], pattern[MAX_PATH];
    DWORD attributes=0; size_t len = wcslen(path), i;
    if (len < 4 || len > MAX_PATH - 4 || path[1] != L':' || path[2] != L'\\') {
        failure = ERROR_BAD_PATHNAME; return FALSE;
    }
    wcscpy(copy, path);
    /* Reject all reparse components, including ancestors. No junction traversal. */
    for (i = 3; i <= len; i++) {
        if (copy[i] == L'\\' || !copy[i]) {
            wchar_t saved = copy[i]; copy[i] = 0;
            attributes = GetFileAttributesW(copy); copy[i] = saved;
            if (attributes == INVALID_FILE_ATTRIBUTES) return check(FALSE);
            if (attributes & FILE_ATTRIBUTE_REPARSE_POINT) { failure = ERROR_REPARSE_TAG_INVALID; return FALSE; }
        }
    }
    if (!tree || !(attributes & FILE_ATTRIBUTE_DIRECTORY)) return TRUE;
    WIN32_FIND_DATAW data;
    swprintf(pattern, MAX_PATH, L"%ls\\*", path);
    HANDLE find = FindFirstFileW(pattern, &data);
    if (find == INVALID_HANDLE_VALUE) {
        if (GetLastError() == ERROR_FILE_NOT_FOUND) return TRUE;
        return check(FALSE);
    }
    BOOL ok = TRUE;
    do {
        if (!wcscmp(data.cFileName, L".") || !wcscmp(data.cFileName, L"..")) continue;
        if (wcslen(path) + wcslen(data.cFileName) + 2 >= MAX_PATH) { failure = ERROR_FILENAME_EXCED_RANGE; ok = FALSE; break; }
        if (data.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) { failure = ERROR_REPARSE_TAG_INVALID; ok = FALSE; break; }
        if (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) {
            swprintf(copy, MAX_PATH, L"%ls\\%ls", path, data.cFileName);
            if (!safe_path(copy, TRUE)) { ok = FALSE; break; }
        }
    } while (FindNextFileW(find, &data));
    if (ok && GetLastError() != ERROR_NO_MORE_FILES) ok = check(FALSE);
    FindClose(find); return ok;
}

static BOOL owned_by_token(PSID owner, PSID user, PSID default_owner) {
    /* TokenOwner is supplied by the kernel, not the selected path or model.
     * It can legitimately be an enabled SE_GROUP_OWNER group (e.g. BA).
     * This does not accept arbitrary groups, Everyone or unrelated owners.
     */
    return EqualSid(owner,user) || EqualSid(owner,default_owner);
}

static BOOL eligible_root(const wchar_t *path, PSID user, PSID default_owner, BOOL require_control) {
    wchar_t volume[MAX_PATH], fs[32]; PSECURITY_DESCRIPTOR sd = NULL; PSID owner = NULL;
    if (!safe_path(path, TRUE)) return FALSE;
    if (!check(GetVolumePathNameW(path, volume, MAX_PATH))) return FALSE;
    if (GetDriveTypeW(volume) != DRIVE_FIXED) { failure = ERROR_NOT_SUPPORTED; return FALSE; }
    if (!check(GetVolumeInformationW(volume, NULL, 0, NULL, NULL, NULL, fs, 32))) return FALSE;
    if (_wcsicmp(fs, L"NTFS")) { failure = ERROR_NOT_SUPPORTED; return FALSE; }
    if (!codecheck(GetNamedSecurityInfoW((LPWSTR)path, SE_FILE_OBJECT, OWNER_SECURITY_INFORMATION, &owner, NULL, NULL, NULL, &sd))) return FALSE;
    BOOL group_owner = !EqualSid(owner,user) && EqualSid(owner,default_owner);
    BOOL ok = owned_by_token(owner,user,default_owner); LocalFree(sd);
    if (!ok) failure = ERROR_INVALID_OWNER;
    if (ok && require_control) {
        /* Check actual DACL authority before any grant or Low-label change.
         * No SeTakeOwnership/SeRestore privilege is enabled by the runner.
         */
        HANDLE handle=CreateFileW(path,WRITE_DAC|READ_CONTROL,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,NULL,OPEN_EXISTING,FILE_FLAG_BACKUP_SEMANTICS,NULL);
        if (handle==INVALID_HANDLE_VALUE) return check(FALSE);
        CloseHandle(handle);
    }
    if (ok && group_owner) default_owner_roots++;
    return ok;
}

static void entry(EXPLICIT_ACCESSW *ea, PSID sid, DWORD mask, ACCESS_MODE mode, DWORD inherit) {
    ZeroMemory(ea, sizeof(*ea)); ea->grfAccessPermissions = mask;
    ea->grfAccessMode = mode; ea->grfInheritance = inherit;
    ea->Trustee.TrusteeForm = TRUSTEE_IS_SID; ea->Trustee.TrusteeType = TRUSTEE_IS_UNKNOWN;
    ea->Trustee.ptstrName = (LPWSTR)sid;
}

static BOOL exact_ace(PACL acl, BYTE type, BYTE flags, DWORD mask, PSID sid) {
    if (!acl) return FALSE;
    for (DWORD i=0; i<acl->AceCount; i++) {
        ACCESS_ALLOWED_ACE *ace = NULL;
        if (!GetAce(acl, i, (LPVOID *)&ace)) return FALSE;
        if (ace->Header.AceType == type && ace->Header.AceFlags == flags && ace->Mask == mask && EqualSid(&ace->SidStart,sid)) return TRUE;
    }
    return FALSE;
}

static BOOL prepare_label_right(const wchar_t *path, PSID user, PSID default_owner) {
    HANDLE handle=CreateFileW(path,WRITE_OWNER|WRITE_DAC,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,NULL,OPEN_EXISTING,FILE_FLAG_BACKUP_SEMANTICS,NULL);
    if (handle!=INVALID_HANDLE_VALUE) { CloseHandle(handle); return TRUE; }
    if (GetLastError()!=ERROR_ACCESS_DENIED) return check(FALSE);
    PACL old=NULL,merged=NULL; PSID owner=NULL; PSECURITY_DESCRIPTOR sd=NULL;
    if (!codecheck(GetNamedSecurityInfoW((LPWSTR)path,SE_FILE_OBJECT,DACL_SECURITY_INFORMATION|OWNER_SECURITY_INFORMATION,&owner,NULL,&old,NULL,&sd))) return FALSE;
    if (!old || !owned_by_token(owner,user,default_owner)) { failure=ERROR_INVALID_OWNER; LocalFree(sd); return FALSE; }
    EXPLICIT_ACCESSW ea; entry(&ea,user,WRITE_OWNER,GRANT_ACCESS,NO_INHERITANCE);
    BOOL ok=codecheck(SetEntriesInAclW(1,&ea,old,&merged));
    if (ok) {
        acl_changed=1;
        ok=codecheck(SetNamedSecurityInfoW((LPWSTR)path,SE_FILE_OBJECT,DACL_SECURITY_INFORMATION,NULL,NULL,merged,NULL));
        if (ok) owner_grants++;
    }
    if (merged) LocalFree(merged);
    LocalFree(sd); return ok;
}

static BOOL grant(const wchar_t *path, PSID capability, PSID low, PSID world, PSID user, PSID default_owner, const wchar_t *sid_text) {
    PACL old = NULL, label = NULL, merged = NULL;
    PSECURITY_DESCRIPTOR sd = NULL;
    EXPLICIT_ACCESSW entries[2]; BYTE label_data[128]; PACL low_acl=(PACL)label_data;
    wchar_t name[256]; BOOL ok = FALSE;
    swprintf(name, 256, L"Local\\InnerHarnessAcl-%ls", sid_text);
    HANDLE mutex = CreateMutexW(NULL, FALSE, name);
    if (!check(mutex != NULL)) return FALSE;
    DWORD wait = WaitForSingleObject(mutex, 10000);
    if (wait != WAIT_OBJECT_0 && wait != WAIT_ABANDONED) { failure=ERROR_TIMEOUT; CloseHandle(mutex); return FALSE; }
    if (!prepare_label_right(path,user,default_owner)) goto done;
    if (!codecheck(GetNamedSecurityInfoW((LPWSTR)path,SE_FILE_OBJECT,DACL_SECURITY_INFORMATION|LABEL_SECURITY_INFORMATION,NULL,NULL,&old,&label,&sd))) goto done;
    /* Refuse null DACL: constructing one would replace unrelated access policy. */
    if (!old) { failure = ERROR_INVALID_ACL; goto done; }
    if (exact_ace(old,ACCESS_ALLOWED_ACE_TYPE,OBJECT_INHERIT_ACE|CONTAINER_INHERIT_ACE,GRANT_MASK,capability) &&
        exact_ace(old,ACCESS_DENIED_ACE_TYPE,CONTAINER_INHERIT_ACE,FILE_DELETE_CHILD,world) &&
        exact_ace(label,SYSTEM_MANDATORY_LABEL_ACE_TYPE,OBJECT_INHERIT_ACE|CONTAINER_INHERIT_ACE,SYSTEM_MANDATORY_LABEL_NO_WRITE_UP,low)) { ok=TRUE; goto done; }
    entry(&entries[0],world,FILE_DELETE_CHILD,DENY_ACCESS,CONTAINER_INHERIT_ACE);
    entry(&entries[1],capability,GRANT_MASK,GRANT_ACCESS,OBJECT_INHERIT_ACE|CONTAINER_INHERIT_ACE);
    if (!codecheck(SetEntriesInAclW(2,entries,old,&merged))) goto done;
    if (!check(InitializeAcl(low_acl,sizeof(label_data),ACL_REVISION))) goto done;
    if (!check(AddMandatoryAce(low_acl,ACL_REVISION,OBJECT_INHERIT_ACE|CONTAINER_INHERIT_ACE,SYSTEM_MANDATORY_LABEL_NO_WRITE_UP,low))) goto done;
    /* This operation propagates inheritance; standing ACL/Low changes are reported. */
    acl_changed = 1;
    ok=codecheck(SetNamedSecurityInfoW((LPWSTR)path,SE_FILE_OBJECT,DACL_SECURITY_INFORMATION|LABEL_SECURITY_INFORMATION,NULL,NULL,merged,low_acl));
done:
    if (merged) LocalFree(merged);
    if (sd) LocalFree(sd);
    ReleaseMutex(mutex); CloseHandle(mutex); return ok;
}

static HANDLE restricted(HANDLE current, PSID workspace, PSID temp, PSID world, PSID low, BOOL writable) {
    PTOKEN_GROUPS groups=token_info(current,TokenGroups); PSID logon=NULL;
    HANDLE token=NULL; SID_AND_ATTRIBUTES sids[4]; DWORD count=0;
    if (!groups) return NULL;
    for (DWORD i=0; i<groups->GroupCount; i++) {
        if ((groups->Groups[i].Attributes & SE_GROUP_LOGON_ID) == SE_GROUP_LOGON_ID) { logon=groups->Groups[i].Sid; break; }
    }
    if (!logon) { failure=ERROR_NO_SUCH_LOGON_SESSION; free(groups); return NULL; }
    ZeroMemory(sids,sizeof(sids));
    sids[count++].Sid=logon; sids[count++].Sid=world;
    if (writable) sids[count++].Sid=workspace;
    sids[count++].Sid=temp;
    stage="CreateRestrictedToken";
    BOOL ok=check(CreateRestrictedToken(current,DISABLE_MAX_PRIVILEGE|LUA_TOKEN|WRITE_RESTRICTED,0,NULL,0,NULL,count,sids,&token));
    free(groups); if (!ok) return NULL;
    BYTE label_buffer[sizeof(TOKEN_MANDATORY_LABEL)+SECURITY_MAX_SID_SIZE];
    PTOKEN_MANDATORY_LABEL label=(PTOKEN_MANDATORY_LABEL)label_buffer;
    ZeroMemory(label_buffer,sizeof(label_buffer)); label->Label.Sid=label_buffer+sizeof(*label); label->Label.Attributes=SE_GROUP_INTEGRITY;
    if (!check(CopySid(SECURITY_MAX_SID_SIZE,label->Label.Sid,low))) goto bad;
    stage="TokenIntegrityLevel";
    if (!check(SetTokenInformation(token,TokenIntegrityLevel,label,sizeof(*label)+GetLengthSid(low)))) goto bad;
    PTOKEN_DEFAULT_DACL original=token_info(token,TokenDefaultDacl);
    if (!original) goto bad;
    if (!original->DefaultDacl) { failure=ERROR_INVALID_ACL; free(original); goto bad; }
    stage="TokenDefaultDacl";
    EXPLICIT_ACCESSW ea; PACL merged=NULL; entry(&ea,temp,FILE_ALL_ACCESS,GRANT_ACCESS,0);
    ok=codecheck(SetEntriesInAclW(1,&ea,original->DefaultDacl,&merged)); free(original);
    if (!ok) goto bad;
    TOKEN_DEFAULT_DACL def; def.DefaultDacl=merged;
    ok=check(SetTokenInformation(token,TokenDefaultDacl,&def,sizeof(def))); LocalFree(merged);
    if (!ok) goto bad;
    return token;
bad: CloseHandle(token); return NULL;
}

/* Windows CRT argv quoting, including quotes and trailing backslashes. */
static wchar_t *command_line(int argc, wchar_t **argv, int start) {
    size_t capacity=1; for (int i=start;i<argc;i++) capacity+=wcslen(argv[i])*2+4;
    if (capacity > 32767) { failure=ERROR_BAD_LENGTH; return NULL; }
    wchar_t *result=calloc(capacity,sizeof(wchar_t)), *p=result;
    if (!result) { failure=ERROR_NOT_ENOUGH_MEMORY; return NULL; }
    for (int i=start;i<argc;i++) {
        if (i>start) *p++=L' ';
        *p++=L'"'; const wchar_t *s=argv[i];
        while (*s) {
            size_t n=0; while (*s==L'\\') { n++; s++; }
            if (*s==L'"' || !*s) { for (size_t j=0;j<n*2;j++) *p++=L'\\'; }
            else for (size_t j=0;j<n;j++) *p++=L'\\';
            if (*s==L'"') *p++=L'\\';
            if (*s) *p++=*s++;
        }
        *p++=L'"';
    }
    *p=0; return result;
}

static BOOL duplicate_standard(DWORD id, HANDLE *out) {
    return check(DuplicateHandle(GetCurrentProcess(),GetStdHandle(id),GetCurrentProcess(),out,0,TRUE,DUPLICATE_SAME_ACCESS));
}

int wmain(int argc,wchar_t **argv) {
    if (argc==2 && !wcscmp(argv[1],L"--version")) { puts("inner-harness-sandbox 1 win7-x64 write-restricted-partial"); return 0; }
    if (argc<10) return 125;
    BOOL writable=!wcscmp(argv[1],L"workspace-write"), started=FALSE, clean=TRUE, assigned=FALSE;
    const char *reason=NULL; DWORD child_exit=125, written=0; ULONGLONG began=GetTickCount64();
    DWORD timeout=wcstoul(argv[8],NULL,10);
    HANDLE current=NULL,token=NULL,job=NULL,inread=NULL,inwrite=NULL,out=NULL,err=NULL;
    PSID world=NULL,low=NULL,work_sid=NULL,temp_sid=NULL; PTOKEN_USER user=NULL; PTOKEN_OWNER default_owner=NULL;
    PROCESS_INFORMATION pi; STARTUPINFOEXW si; SIZE_T attr_size=0; BOOL attributes_ready=FALSE;
    ZeroMemory(&pi,sizeof(pi)); ZeroMemory(&si,sizeof(si)); si.StartupInfo.cb=sizeof(si);
    wchar_t *command=NULL;
    HANDLE report=CreateFileW(argv[7],GENERIC_WRITE,FILE_SHARE_READ,NULL,CREATE_ALWAYS,FILE_ATTRIBUTE_NORMAL,NULL);
    if (report==INVALID_HANDLE_VALUE) return 125;
    if ((!writable && wcscmp(argv[1],L"read-only")) || !timeout || timeout>300000) { failure=ERROR_INVALID_PARAMETER; goto done; }
    stage="parent_job"; BOOL in_job=FALSE;
    if (!check(IsProcessInJob(GetCurrentProcess(),NULL,&in_job))) goto done;
    /* Win7 cannot nest Jobs. Modern hosts may already be in a compatible Job. */
    if (in_job) {
        typedef LONG (WINAPI *VERSION_FN)(OSVERSIONINFOW *);
        VERSION_FN version_fn=(VERSION_FN)(void *)GetProcAddress(GetModuleHandleW(L"ntdll.dll"),"RtlGetVersion");
        OSVERSIONINFOW version; ZeroMemory(&version,sizeof(version)); version.dwOSVersionInfoSize=sizeof(version);
        if (!version_fn || version_fn(&version) || version.dwMajorVersion<6 || (version.dwMajorVersion==6 && version.dwMinorVersion<2)) { failure=ERROR_NOT_SUPPORTED; goto done; }
    }
    stage="token";
    if (!check(OpenProcessToken(GetCurrentProcess(),TOKEN_QUERY|TOKEN_DUPLICATE|TOKEN_ASSIGN_PRIMARY|TOKEN_ADJUST_DEFAULT,&current))) goto done;
    user=token_info(current,TokenUser); if (!user) goto done;
    default_owner=token_info(current,TokenOwner); if (!default_owner) goto done;
    if (!check(ConvertStringSidToSidW(L"S-1-1-0",&world)) || !check(ConvertStringSidToSidW(L"S-1-16-4096",&low)) ||
        !check(ConvertStringSidToSidW(argv[5],&work_sid)) || !check(ConvertStringSidToSidW(argv[6],&temp_sid))) goto done;
    stage="validate_workspace";
    if (!eligible_root(argv[2],user->User.Sid,default_owner->Owner,writable)) goto done;
    stage="validate_temp";
    if (!eligible_root(argv[3],user->User.Sid,default_owner->Owner,TRUE)) goto done;
    stage="workspace_acl";
    if (writable && !grant(argv[2],work_sid,low,world,user->User.Sid,default_owner->Owner,argv[5])) goto done;
    stage="temp_acl";
    if (!grant(argv[3],temp_sid,low,world,user->User.Sid,default_owner->Owner,argv[6])) goto done;
    stage="restricted_token"; token=restricted(current,work_sid,temp_sid,world,low,writable); if (!token) goto done;
    stage="job"; job=CreateJobObjectW(NULL,NULL); if (!check(job!=NULL)) goto done;
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits; ZeroMemory(&limits,sizeof(limits)); limits.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    if (!check(SetInformationJobObject(job,JobObjectExtendedLimitInformation,&limits,sizeof(limits)))) goto done;
    stage="handles";
    SECURITY_ATTRIBUTES sa={sizeof(sa),NULL,TRUE};
    if (!check(CreatePipe(&inread,&inwrite,&sa,0)) || !check(SetHandleInformation(inwrite,HANDLE_FLAG_INHERIT,0)) ||
        !duplicate_standard(STD_OUTPUT_HANDLE,&out) || !duplicate_standard(STD_ERROR_HANDLE,&err)) goto done;
    HANDLE inherited[3]={inread,out,err};
    InitializeProcThreadAttributeList(NULL,1,0,&attr_size);
    si.lpAttributeList=HeapAlloc(GetProcessHeap(),0,attr_size);
    if (!si.lpAttributeList) { failure=ERROR_NOT_ENOUGH_MEMORY; goto done; }
    if (!check(InitializeProcThreadAttributeList(si.lpAttributeList,1,0,&attr_size))) goto done;
    attributes_ready=TRUE;
    if (!check(UpdateProcThreadAttribute(si.lpAttributeList,0,PROC_THREAD_ATTRIBUTE_HANDLE_LIST,inherited,sizeof(inherited),NULL,NULL))) goto done;
    si.StartupInfo.dwFlags=STARTF_USESTDHANDLES|STARTF_USESHOWWINDOW; si.StartupInfo.wShowWindow=SW_HIDE;
    si.StartupInfo.hStdInput=inread; si.StartupInfo.hStdOutput=out; si.StartupInfo.hStdError=err;
    command=command_line(argc,argv,9); if (!command) goto done;
    stage="create_restricted_child";
    if (!check(CreateProcessAsUserW(token,argv[9],command,NULL,NULL,TRUE,CREATE_SUSPENDED|CREATE_UNICODE_ENVIRONMENT|EXTENDED_STARTUPINFO_PRESENT,NULL,argv[2],&si.StartupInfo,&pi))) goto done;
    stage="assign_job"; if (!check(AssignProcessToJobObject(job,pi.hProcess))) goto done; assigned=TRUE;
    /* Parent authorization, then resume, then GO. No generated code before all checks. */
    stage="authorize"; char go[3]; DWORD got=0;
    if (!check(ReadFile(GetStdHandle(STD_INPUT_HANDLE),go,3,&got,NULL)) || got!=3 || memcmp(go,"GO\n",3)) { failure=ERROR_CANCELLED; goto done; }
    stage="resume"; if (!check(ResumeThread(pi.hThread)!=((DWORD)-1))) goto done;
    if (!check(WriteFile(inwrite,"GO\n",3,&written,NULL)) || written!=3) goto done;
    started=TRUE; CloseHandle(inwrite); inwrite=NULL;
    CloseHandle(inread); inread=NULL; CloseHandle(out); out=NULL; CloseHandle(err); err=NULL;
    stage="running";
    while (WaitForSingleObject(pi.hProcess,20)==WAIT_TIMEOUT) {
        DWORD available=0;
        if (!PeekNamedPipe(GetStdHandle(STD_INPUT_HANDLE),NULL,0,NULL,&available,NULL) || available) { reason="cancelled"; break; }
        if (GetTickCount64()-began >= timeout) { reason="timeout"; break; }
    }
    GetExitCodeProcess(pi.hProcess,&child_exit);
done:
    if (pi.hProcess && !assigned) { TerminateProcess(pi.hProcess,125); WaitForSingleObject(pi.hProcess,3000); }
    if (job) {
        if (!TerminateJobObject(job,125)) clean=FALSE;
        ULONGLONG end=GetTickCount64()+3000; JOBOBJECT_BASIC_ACCOUNTING_INFORMATION info;
        for (;;) {
            if (!QueryInformationJobObject(job,JobObjectBasicAccountingInformation,&info,sizeof(info),NULL)) { clean=FALSE; break; }
            if (!info.ActiveProcesses) break;
            if (GetTickCount64()>=end) { clean=FALSE; break; }
            Sleep(10);
        }
        CloseHandle(job);
    }
    if (pi.hProcess) { WaitForSingleObject(pi.hProcess,3000); GetExitCodeProcess(pi.hProcess,&child_exit); CloseHandle(pi.hProcess); }
    if (pi.hThread) CloseHandle(pi.hThread);
    if (inread) CloseHandle(inread);
    if (inwrite) CloseHandle(inwrite);
    if (out) CloseHandle(out);
    if (err) CloseHandle(err);
    if (token) CloseHandle(token);
    if (current) CloseHandle(current);
    if (world) LocalFree(world);
    if (low) LocalFree(low);
    if (work_sid) LocalFree(work_sid);
    if (temp_sid) LocalFree(temp_sid);
    if (si.lpAttributeList) {
        if (attributes_ready) DeleteProcThreadAttributeList(si.lpAttributeList);
        HeapFree(GetProcessHeap(),0,si.lpAttributeList);
    }
    BOOL default_owner_is_user = default_owner && user && EqualSid(default_owner->Owner,user->User.Sid);
    free(default_owner); free(user); free(command);
    if (!started && !reason) reason="sandbox_unavailable";
    if (!clean) reason="cleanup_failed";
    char buffer[1024]; int size=snprintf(buffer,sizeof(buffer),"{\"protocol\":1,\"enforced\":%s,\"cleanupVerified\":%s,\"exitCode\":%lu,\"errorKind\":%s%s%s,\"stage\":\"%s\",\"win32Error\":%lu,\"aclMayHaveChanged\":%s,\"ownerWriteOwnerGrants\":%d,\"ownerPolicy\":\"user-or-token-default-owner\",\"defaultOwnerIsUser\":%s,\"defaultOwnerRootsAccepted\":%d}",started?"true":"false",clean?"true":"false",(unsigned long)child_exit,reason?"\"":"",reason?reason:"null",reason?"\"":"",stage,(unsigned long)failure,acl_changed?"true":"false",owner_grants,default_owner_is_user?"true":"false",default_owner_roots);
    WriteFile(report,buffer,(DWORD)size,&written,NULL); FlushFileBuffers(report); CloseHandle(report);
    return started && clean ? 0 : 125;
}
