/* Test-only OS metadata fixture. Never included in the product package.
 * Simulates the reported token-default-owner Administrators SID using real
 * scratch filesystem ACLs and the real runner/child process implementation.
 */
#define _WIN32_WINNT 0x0601
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <aclapi.h>
#include <sddl.h>

static PSID fixture_admins;

static BOOL fixture_token_info(HANDLE token, TOKEN_INFORMATION_CLASS kind,
                              LPVOID data, DWORD bytes, PDWORD needed) {
#ifndef OWNER_FIXTURE_FOREIGN
    if (kind == TokenOwner) {
        DWORD size = (DWORD)sizeof(TOKEN_OWNER) + GetLengthSid(fixture_admins);
        *needed = size;
        if (!data || bytes < size) { SetLastError(ERROR_INSUFFICIENT_BUFFER); return FALSE; }
        PTOKEN_OWNER owner = data;
        owner->Owner = (BYTE *)data + sizeof(TOKEN_OWNER);
        return CopySid(GetLengthSid(fixture_admins), owner->Owner, fixture_admins);
    }
#endif
    return GetTokenInformation(token, kind, data, bytes, needed);
}

static DWORD fixture_named_info(LPWSTR path, SE_OBJECT_TYPE type, SECURITY_INFORMATION info,
                                PSID *owner, PSID *group, PACL *dacl, PACL *sacl,
                                PSECURITY_DESCRIPTOR *descriptor) {
    DWORD error = GetNamedSecurityInfoW(path,type,info,owner,group,dacl,sacl,descriptor);
    if (!error && owner) *owner = fixture_admins;
    return error;
}

#define GetTokenInformation fixture_token_info
#define GetNamedSecurityInfoW fixture_named_info
#define wmain fixture_runner_main
#include "../runner.c"
#undef wmain
#undef GetNamedSecurityInfoW
#undef GetTokenInformation

int wmain(int argc, wchar_t **argv) {
    if (!ConvertStringSidToSidW(L"S-1-5-32-544", &fixture_admins)) return 124;
    int result = fixture_runner_main(argc,argv);
    LocalFree(fixture_admins);
    return result;
}
