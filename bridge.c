// The Bat! CP API, x64 12.4.1 and 12.4.2.
// The private message-only window receives one fixed-length signed IPC packet.
#define COBJMACROS
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <tlhelp32.h>
#include <objidl.h>
#include <ole2.h>
#include <bcrypt.h>
#include <stdint.h>
#include <string.h>
#include "key.h"

#define EXPORT __declspec(dllexport)
#ifdef MOCK_API
#define CLASSNAME L"MailTrash.Mock.2"
#else
#define CLASSNAME L"MailTrash.MCP.2"
#endif
#define MAX_HDR 131072
#define MAX_LOOKUP 2048
typedef struct { void **v; } *Obj;
typedef HRESULT (WINAPI *ByName)(Obj, const WCHAR*, Obj*);
typedef HRESULT (WINAPI *List)(Obj, Obj, Obj*);
typedef HRESULT (WINAPI *Item)(Obj, int, Obj*);
typedef int (WINAPI *Count)(Obj);
typedef HRESULT (WINAPI *Update)(Obj);
typedef HRESULT (WINAPI *Size)(Obj, int*);
typedef HRESULT (WINAPI *Save)(Obj, IStream*, int, int);
typedef HRESULT (WINAPI *Move)(Obj, Obj);
typedef HRESULT (WINAPI *GetFlags)(Obj, DWORD*);
typedef HRESULT (WINAPI *SetFlags)(Obj, DWORD, DWORD);
#define FLAG_DELETED 0x00000001u
#define FLAG_READ 0x00000002u
typedef ULONG (WINAPI *Ref)(Obj);
typedef struct {
    uint64_t until;
    DWORD mode, offset;
    BYTE digest[32], mac[32];
} Request;
_Static_assert(sizeof(Request)==80, "IPC packet");
enum { PROBE=0, CHECK=1, LEGACY_MOVE=2, PREVIEW=3, LOCATE=4,
       LOCATE_TRASH=5, CHECK_TRASH=6, RESTORE=7, MOVE=8, MARK_PENDING=9,
       STATUS_TRASH=10, STATUS_INBOX=11 };
enum { MOVED=1, MATCH=2, READY=3, ABI=4, FOLDERS=5, READ_ERROR=6,
       STALE=7, UNCERTAIN=8, DENIED=9, LIST_ERROR=10, COUNT_ERROR=11,
       ITEM_ERROR=12, STREAM_ERROR=13, EMPTY_LIST=14, PREVIEW_OK=15,
       MOVED_READ_UNKNOWN=16, READ_OK=17, UNREAD=18, DELETED_ENTRY=19 };
// Only an uncertain MOVE can authorize one delayed flag update in Trash.
static BYTE pending_digest[32];
static uint64_t pending_until;
static Obj core;
static HWND endpoint;
static HINSTANCE module;
static DWORD owner_thread;
static HHOOK bootstrap;
static HANDLE init_done, init_thread;
static SRWLOCK lifecycle = SRWLOCK_INIT;
static LONG busy;
static uint64_t last;
static SRWLOCK guard = SRWLOCK_INIT;
static void drop(Obj x) { if(x) ((Ref)x->v[2])(x); }

// Require the exact interface layout of the installed release, including COM thunks.
// Only call published interface methods. Never call a computed executable address.
#ifndef MOCK_API
// All twelve CP API entries were checked against the 12.4.2 interface
// tables and method names. The block moved by the same amount for all five
// interfaces. Select the layout once from the GetAccountByName entry.
static uintptr_t api_shift;
static int slot(Obj o, int n, uintptr_t rva) {
    return o && (uintptr_t)o->v[n] == (uintptr_t)GetModuleHandleW(NULL)+rva+api_shift;
}
#else
static int slot(Obj o, int n, uintptr_t rva) { return o && o->v[n]; }
#endif

static int sha(BYTE *data, ULONG len, BYTE *result, int sign) {
    BCRYPT_ALG_HANDLE alg=NULL;
    if(BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL,
                      sign ? BCRYPT_ALG_HANDLE_HMAC_FLAG : 0)<0) return 0;
    BCRYPT_HASH_HANDLE h=NULL;
    int ok=BCryptCreateHash(alg,&h,NULL,0,sign ? (PUCHAR)key : NULL,
                           sign ? sizeof(key) : 0,0)>=0 &&
           BCryptHashData(h,data,len,0)>=0 && BCryptFinishHash(h,result,32,0)>=0;
    if(h) BCryptDestroyHash(h);
    BCryptCloseAlgorithmProvider(alg,0);
    return ok;
}

// /EXPORTU renders a single "To: <addr>" as "To: addr". Keep every
// address byte. Never rewrite lists, names, folded or quoted addresses.
static int export_to(BYTE *buf, int len) {
    for(int start=0;start<len;) {
        int end=start;
        while(end<len && buf[end]!='\n') end++;
        if(end-start>=9 && !memcmp(buf+start,"To: <",5) && buf[end-1]=='>' &&
           (end+1>=len || (buf[end+1]!=' ' && buf[end+1]!='\t'))) {
            int at=-1;
            for(int j=start+5;j<end-1;j++) {
                BYTE c=buf[j];
                if(c=='@' && at<0) at=j;
                else if(!((c>='A' && c<='Z') || (c>='a' && c<='z') ||
                          (c>='0' && c<='9') || c=='.' || c=='_' || c=='+' || c=='-'))
                    return len;
            }
            if(at>start+5 && at<end-2) {
                memmove(buf+start+4,buf+start+5,end-start-6);
                memmove(buf+end-2,buf+end,len-end);
                return len-2;
            }
        }
        start=end+1;
    }
    return len;
}

// Same normalization as search.fingerprint. Never copy attachments into IPC.
static int header(Obj m, BYTE *digest, BYTE *output, BOOL hash_only) {
    int size=0, ok=-1;
    IStream *s=NULL;
    if(!slot(m,28,0x253d2a3) || !slot(m,21,0x253d264) ||
       ((Size)m->v[28])(m,&size)!=S_OK || size<4 ||
       CreateStreamOnHGlobal(NULL,TRUE,&s)!=S_OK) return -1;
    int n=size>MAX_HDR+4 ? MAX_HDR+4 : size;
    BYTE *buf=HeapAlloc(GetProcessHeap(),0,n);
    LARGE_INTEGER zero={0};
    ULONG got=0;
    if(buf && SUCCEEDED(((Save)m->v[21])(m,s,0,n)) &&
       IStream_Seek(s,zero,STREAM_SEEK_SET,NULL)==S_OK &&
       SUCCEEDED(IStream_Read(s,buf,n,&got)) && got==(ULONG)n) {
        int used=0;
        for(int i=0;i<n;i++) {
            if(buf[i]=='\r' && i+1<n && buf[i+1]=='\n') continue;
            if(buf[i]=='\n' && used && buf[used-1]=='\n') {
                BYTE hash[32];
                if(used>1 && used<=MAX_HDR) {
                    used=export_to(buf,used-1)+1;
                    if(output && !hash_only) {
                        memcpy(output,buf,used-1);
                        ok=used-1;
                    } else if(sha(buf,used-1,hash,0)) {
                        if(digest) ok=!memcmp(hash,digest,32);
                        else { memcpy(output,hash,32); ok=32; }
                    }
                }
                break;
            }
            buf[used++]=buf[i];
        }
    }
    if(buf) { SecureZeroMemory(buf,n); HeapFree(GetProcessHeap(),0,buf); }
    IStream_Release(s);
    return ok;
}

static int total(Obj f) { return ((Count)f->v[28])(f); }
static DWORD read_state(Obj msg) {
    DWORD flags=0;
    if(!slot(msg,22,0x253d26d) || ((GetFlags)msg->v[22])(msg,&flags)!=S_OK)
        return READ_ERROR;
    if(flags & FLAG_DELETED) return DELETED_ENTRY;
    return flags & FLAG_READ ? READ_OK : UNREAD;
}
// Private pagefile-backed mapping created by the caller for this request only.
// A random 256-bit channel identifier is authenticated by the request MAC.
static int preview(Obj f, Request *r) {
    WCHAR name[100]=L"Local\\MailTrash-";
    const WCHAR *hex=L"0123456789abcdef";
    size_t k=lstrlenW(name);
    for(int i=0;i<32;i++) {
        name[k++]=hex[r->digest[i]>>4]; name[k++]=hex[r->digest[i]&15];
    }
    HANDLE h=OpenFileMappingW(FILE_MAP_WRITE,FALSE,name);
    if(!h) return DENIED;
    // LOCATE reads only requested hashes and writes matching offsets, never headers.
    BOOL status=r->mode==STATUS_TRASH || r->mode==STATUS_INBOX;
    BOOL locate=r->mode==LOCATE || r->mode==LOCATE_TRASH || status;
    DWORD stride=locate ? 36 : MAX_HDR+4;
    BYTE *out=MapViewOfFile(h,FILE_MAP_WRITE,0,0,stride*r->offset);
    int rc=LIST_ERROR;
    Obj list=NULL;
    if(!out || FAILED(((List)f->v[25])(f,NULL,&list)) ||
       !slot(list,3,0x253e5d1) || !slot(list,4,0x253e5da)) goto done;
    int n=((Count)list->v[3])(list);
    if(!n && slot(list,17,0x253e64f) && ((Update)list->v[17])(list)==S_OK)
        n=((Count)list->v[3])(list);
    if(n<=0 && total(f)>0) {rc=EMPTY_LIST; goto done;}
    int bound=locate ? MAX_LOOKUP : (int)r->offset;
    for(int i=0;i<bound && i<n;i++) {
        Obj msg=NULL;
        if(GetTickCount64()>=r->until ||
           FAILED(((Item)list->v[4])(list,n-1-i,&msg)) || !msg) {
            drop(msg); rc=ITEM_ERROR; goto done;
        }
        BYTE digest[32];
        BYTE *row=locate ? NULL : out+i*stride;
        int len=header(msg,NULL,locate ? digest : row+4,locate);
        if(len<=0) {drop(msg); rc=STREAM_ERROR; goto done;}
        if(locate) {
            for(DWORD j=0;j<r->offset;j++) {
                BYTE *entry=out+j*stride;
                if(memcmp(digest,entry,32)) continue;
                DWORD offset;
                memcpy(&offset,entry+32,4);
                if(offset) offset=MAXDWORD;
                else if(status) offset=read_state(msg);
                else offset=(DWORD)i+1;
                memcpy(entry+32,&offset,4);
            }
        } else memcpy(row,&len,4);
        drop(msg);
    }
    rc=PREVIEW_OK;
done:
    drop(list);
    if(out) UnmapViewOfFile(out);
    CloseHandle(h);
    return rc;
}

static Obj get(Obj f, int offset, int *error) {
    Obj list=NULL, m=NULL;
    *error=LIST_ERROR;
    if(SUCCEEDED(((List)f->v[25])(f,NULL,&list)) &&
       slot(list,3,0x253e5d1) && slot(list,4,0x253e5da)) {
        int n=((Count)list->v[3])(list);
        if(!n && slot(list,17,0x253e64f) && ((Update)list->v[17])(list)==S_OK)
            n=((Count)list->v[3])(list);
        *error=n==0 ? EMPTY_LIST : COUNT_ERROR;
        // A list may exclude messages counted by the folder. An index is only a hint.
        // The original digest and the folder's before/after counts remain mandatory.
        if(n>=offset) {
            *error=ITEM_ERROR;
            // The 12.4.1 GetItem implementation can return a positive AddRef result.
            if(FAILED(((Item)list->v[4])(list,n-offset,&m))) {
                drop(m); m=NULL;
            }
        }
    }
    drop(list);
    return m;
}

static BOOL flag_api(Obj m) {
    return slot(m,22,0x253d26d) && slot(m,23,0x253d276);
}

// ITBPMessage.GetFlags(out Cardinal), SetFlags(FlagsOn, FlagsOff).
// Run only on a verified object in Trash. Never write the whole flags word.
static BOOL ensure_read(Obj copy, uint64_t until) {
    DWORD flags=0;
    if(!flag_api(copy) || ((GetFlags)copy->v[22])(copy,&flags)!=S_OK) return FALSE;
    if(flags & FLAG_DELETED) return FALSE;
    if(flags & FLAG_READ) return TRUE;
    if(GetTickCount64()>=until || ((SetFlags)copy->v[23])(copy,FLAG_READ,0)!=S_OK)
        return FALSE;
    return read_state(copy)==READ_OK;
}

static int run(Obj api, Request *r) {
    // The Bat! waits for its own task executor in MoveToFolder. Its Delphi
    // TThread.CheckTerminated raises if invoked from a foreign worker thread.
    if(!owner_thread || GetCurrentThreadId()!=owner_thread) return DENIED;
    Obj acc=NULL, in=NULL, trash=NULL, msg=NULL, copy=NULL;
    int rc=ABI;
    if(!slot(api,7,0x254fe55)) goto done;
    if(((ByName)api->v[7])(api,L"Konto Demo",&acc)!=S_OK ||
       !slot(acc,24,0x2546793)) goto done;
    rc=FOLDERS;
    ByName byname=(ByName)acc->v[24];
    if(byname(acc,L"Inbox",&in)!=S_OK || byname(acc,L"Trash",&trash)!=S_OK ||
       !in || !trash || in==trash) goto done;
    rc=ABI;
    if(!slot(in,25,0x254703c) || !slot(in,28,0x2547057) ||
       !slot(trash,25,0x254703c) || !slot(trash,28,0x2547057)) goto done;
    if(r->mode==PROBE) {rc=READY; goto done;}
    BOOL reverse=r->mode==LOCATE_TRASH || r->mode==CHECK_TRASH || r->mode==RESTORE ||
                 r->mode==MARK_PENDING || r->mode==STATUS_TRASH;
    if(r->mode==MARK_PENDING) {
        if(GetTickCount64()>=pending_until || memcmp(pending_digest,r->digest,32)) {
            rc=DENIED; goto done;
        }
        pending_until=0;
    }
    Obj src=reverse ? trash : in, dst=reverse ? in : trash;
    if(r->mode==PREVIEW || r->mode==LOCATE || r->mode==LOCATE_TRASH ||
       r->mode==STATUS_TRASH || r->mode==STATUS_INBOX) {
        rc=preview(src,r); goto done;
    }
    int before=total(src), previous=total(dst);
    rc=READ_ERROR;
    if(before<(int)r->offset || previous<0 || previous==INT_MAX) goto done;
    msg=get(src,r->offset,&rc);
    if(!slot(msg,18,0x253d249)) goto done;
    int match=header(msg,r->digest,NULL,FALSE);
    if(match<0) { rc=STREAM_ERROR; goto done; }
    rc=STALE;
    if(!match || total(src)!=before || total(dst)!=previous) goto done;
    if(r->mode==MARK_PENDING) {
        rc=ensure_read(msg,r->until) ? READ_OK : MOVED_READ_UNKNOWN;
        goto done;
    }
    if(!reverse && !flag_api(msg)) {rc=ABI; goto done;}
    // The native list also includes soft-deleted records until compaction.
    DWORD state=read_state(msg);
    if(state==DELETED_ENTRY || state==READ_ERROR) {rc=STALE; goto done;}
    if(r->mode==CHECK || r->mode==CHECK_TRASH) {rc=MATCH; goto done;}
    rc=DENIED;
    if((r->mode!=MOVE && r->mode!=LEGACY_MOVE && r->mode!=RESTORE) ||
       GetTickCount64()>=r->until) goto done;
    pending_until=0;
    rc=UNCERTAIN;
    HRESULT moved=((Move)msg->v[18])(msg,dst);
    if(r->mode==MOVE) {
        memcpy(pending_digest,r->digest,32);
        pending_until=GetTickCount64()+150000;
    }
    if(FAILED(moved) || total(src)!=before-1 || total(dst)!=previous+1) goto done;
    int ignored;
    copy=get(dst,1,&ignored);
    if(copy && header(copy,r->digest,NULL,FALSE)==1) {
        pending_until=0;
        BOOL read=reverse || ensure_read(copy,r->until);
        // Legacy clients only understand a move receipt, not a read receipt.
        rc=(read || r->mode==LEGACY_MOVE) ? MOVED : MOVED_READ_UNKNOWN;
    }
done:
    drop(copy); drop(msg); drop(trash); drop(in); drop(acc);
    return rc;
}

static int dispatch(Request r) {
    BYTE mac[32];
    uint64_t now=GetTickCount64();
    if(r.until<=now || r.until>now+15000 || r.until<=last ||
       r.mode>STATUS_INBOX || (r.mode && (!r.offset || r.offset>MAX_LOOKUP)) ||
       (r.mode==PREVIEW && r.offset>100) ||
       ((r.mode==LOCATE || r.mode==LOCATE_TRASH || r.mode==STATUS_TRASH ||
         r.mode==STATUS_INBOX) && r.offset>10) ||
       !sha((BYTE*)&r,48,mac,1) || memcmp(mac,r.mac,32)) return DENIED;
    last=r.until;
    AcquireSRWLockShared(&guard);
    Obj api=core;
    if(api) ((Ref)api->v[1])(api);
    ReleaseSRWLockShared(&guard);
    int rc=run(api,&r);
    drop(api);
    return rc;
}

static LRESULT CALLBACK ipc(HWND w,UINT u,WPARAM wp,LPARAM lp) {
    if(u==WM_NCDESTROY && endpoint==w) endpoint=NULL;
    if(u==WM_COPYDATA) {
        COPYDATASTRUCT *s=(COPYDATASTRUCT*)lp;
        if(!s || s->dwData!=0x50414331 || s->cbData!=sizeof(Request) ||
           !s->lpData || InterlockedCompareExchange(&busy,1,0)) return DENIED;
        Request r;
        memcpy(&r,s->lpData,sizeof(r));
        int rc=dispatch(r);
        InterlockedExchange(&busy,0);
        return rc;
    }
    return DefWindowProcW(w,u,wp,lp);
}

EXPORT int WINAPI TBP_GetName(char *buf,int n) {
    const char name[]="Mail Trash MCP (x64)";
    int len=sizeof(name)-1;
    if(buf && n>=len) memcpy(buf,name,len);
    return len;
}
EXPORT int WINAPI TBP_GetStatus(void) {return 0;}
EXPORT int WINAPI TBP_NeedCOM(void) {return 1;}
// Find the initial thread of this process only. Never fall back to the
// caller: plugin loading can take place on a short-lived background thread.
static DWORD initial_thread(void) {
    HANDLE snap=CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD,0);
    if(snap==INVALID_HANDLE_VALUE) return 0;
    THREADENTRY32 e={.dwSize=sizeof(e)};
    FILETIME first={0},creation,exit_time,kernel,user;
    DWORD tid=0;
    if(Thread32First(snap,&e)) do {
        if(e.th32OwnerProcessID!=GetCurrentProcessId()) continue;
        HANDLE t=OpenThread(THREAD_QUERY_LIMITED_INFORMATION,FALSE,e.th32ThreadID);
        if(!t) continue;
        if(GetProcessIdOfThread(t)==GetCurrentProcessId() &&
           GetThreadTimes(t,&creation,&exit_time,&kernel,&user) &&
           (!tid || CompareFileTime(&creation,&first)<0)) {
            first=creation; tid=e.th32ThreadID;
        }
        CloseHandle(t);
    } while(Thread32Next(snap,&e));
    CloseHandle(snap);
    return tid;
}

static void create_endpoint(void) {
    if(endpoint || GetCurrentThreadId()!=owner_thread) return;
    WNDCLASSW wc={0};
    wc.lpfnWndProc=ipc;
    wc.hInstance=module;
    wc.lpszClassName=CLASSNAME;
    if(RegisterClassW(&wc) || GetLastError()==ERROR_CLASS_ALREADY_EXISTS)
        endpoint=CreateWindowExW(0,CLASSNAME,L"",0,0,0,0,0,HWND_MESSAGE,NULL,module,NULL);
}

// Bootstrap our own message-only endpoint once, on the host's initial thread.
// No input/messages are inspected or changed. The callback is removed immediately.
static LRESULT CALLBACK start_on_owner(int code,WPARAM wp,LPARAM lp) {
    if(code>=0 && GetCurrentThreadId()==owner_thread) {
        AcquireSRWLockExclusive(&lifecycle);
        if(bootstrap) {
            UnhookWindowsHookEx(bootstrap); bootstrap=NULL;
            create_endpoint();
            SetEvent(init_done);
        }
        ReleaseSRWLockExclusive(&lifecycle);
    }
    return CallNextHookEx(NULL,code,wp,lp);
}
// Keep registration alive even if the thread which loaded the DLL exits.
// This helper never calls the mail API or inspects a queued message.
static DWORD WINAPI register_endpoint(void *unused) {
    AcquireSRWLockExclusive(&lifecycle);
    if(owner_thread && !endpoint && WaitForSingleObject(init_done,0)==WAIT_TIMEOUT) {
        bootstrap=SetWindowsHookExW(WH_GETMESSAGE,start_on_owner,NULL,owner_thread);
        if(bootstrap) PostThreadMessageW(owner_thread,WM_NULL,0,0);
    }
    ReleaseSRWLockExclusive(&lifecycle);
    WaitForSingleObject(init_done,30000);
    AcquireSRWLockExclusive(&lifecycle);
    if(bootstrap) { UnhookWindowsHookEx(bootstrap); bootstrap=NULL; }
    ReleaseSRWLockExclusive(&lifecycle);
    return 0;
}
EXPORT void WINAPI TBP_Initialize(void) {
    AcquireSRWLockExclusive(&lifecycle);
    if(!endpoint && !init_thread) {
        owner_thread=initial_thread();
        if(owner_thread==GetCurrentThreadId()) create_endpoint();
        else if(owner_thread) {
            // Current process, one nonzero thread ID, no DLL injection.
            init_done=CreateEventW(NULL,TRUE,FALSE,NULL);
            if(init_done) {
                init_thread=CreateThread(NULL,0,register_endpoint,NULL,0,NULL);
                if(!init_thread) { CloseHandle(init_done); init_done=NULL; }
            }
        }
    }
    ReleaseSRWLockExclusive(&lifecycle);
}
EXPORT int WINAPI TBP_SetCoreBridge(Obj obj) {
    // 12.4.1 supplies the bridge but can omit the optional MainWindowLoaded event.
    // Publish the endpoint even on ABI mismatch so a probe can explain the failure.
    if(obj) TBP_Initialize();
#ifndef MOCK_API
    if(obj) {
        uintptr_t entry=(uintptr_t)obj->v[7]-(uintptr_t)GetModuleHandleW(NULL);
        if(entry!=0x254fe55 && entry!=0x25957d5) return 1;
        api_shift=entry-0x254fe55;
    }
#endif
    if(obj && !slot(obj,7,0x254fe55)) return 1;
    if(obj) ((Ref)obj->v[1])(obj);
    AcquireSRWLockExclusive(&guard);
    Obj prev=core;
    core=obj;
    ReleaseSRWLockExclusive(&guard);
    drop(prev);
    return 0;
}
EXPORT int WINAPI TBP_MainWindowLoaded(void) {
    TBP_Initialize();
    return 0;
}
EXPORT void WINAPI TBP_Finalize(void) {
    AcquireSRWLockExclusive(&lifecycle);
    if(init_done) SetEvent(init_done);
    if(bootstrap) { UnhookWindowsHookEx(bootstrap); bootstrap=NULL; }
    HWND w=endpoint;
    ReleaseSRWLockExclusive(&lifecycle);
    if(init_thread) {
        WaitForSingleObject(init_thread,INFINITE);
        CloseHandle(init_thread); CloseHandle(init_done);
        init_thread=init_done=NULL;
    }
    if(w) {
        if(GetCurrentThreadId()==owner_thread) DestroyWindow(w);
        else SendMessageW(w,WM_CLOSE,0,0);
    }
    UnregisterClassW(CLASSNAME,module);
    TBP_SetCoreBridge(NULL);
}
#ifndef MOCK_API
BOOL WINAPI DllMain(HINSTANCE inst,DWORD reason,void *reserved) {
    if(reason==DLL_PROCESS_ATTACH) module=inst;
    return TRUE;
}
#endif
