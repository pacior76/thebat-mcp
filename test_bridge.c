#define MOCK_API
#undef NDEBUG
#include "bridge.c"
#include <stdio.h>
#include <assert.h>

static void *av[32],*fv[32],*lv[32],*mv[32],*cv[32];
static struct { void **v; int count; } inbox={fv,3}, bin={fv,1},
    account={av}, mx={mv}, in_bin={mv}, other={mv}, cb={cv}, il={lv}, tl={lv};
static char raw[]="From: newsletter@example.invalid\r\nTo: <a@b.invalid>\r\nSubject: Kupon\r\nMessage-ID: <1@x>\r\n\r\nBody";
static BYTE norm[]="From: newsletter@example.invalid\nTo: a@b.invalid\nSubject: Kupon\nMessage-ID: <1@x>";
static int moves, fail;
static DWORD flags=0x80, src_flags=0x80;
static int writes, flag_error;
static DWORD main_tid;
static ULONG ref(Obj o) {return 1;}
static HRESULT account_name(Obj o,const WCHAR *s,Obj *a) {
    assert(o==(Obj)&cb && !wcscmp(s,L"Konto Demo")); *a=(Obj)&account; return S_OK;
}
static HRESULT folder(Obj o,const WCHAR *s,Obj *f) {
    assert(o==(Obj)&account);
    if(!wcscmp(s,L"Inbox")) *f=(Obj)&inbox;
    else if(!wcscmp(s,L"Trash") && fail!=1) *f=(Obj)&bin;
    else return E_FAIL;
    return S_OK;
}
static HRESULT list(Obj o,Obj flt,Obj *l) {
    assert(!flt);
    *l=o==(Obj)&inbox ? (Obj)&il : (Obj)&tl;
    return S_OK;
}
static int count(Obj o) {return (o==(Obj)&inbox || o==(Obj)&il) ? inbox.count : bin.count;}
static HRESULT item(Obj o,int i,Obj *m) {
    assert(i>=0 && i<count(o));
    *m=o==(Obj)&tl ? (Obj)&in_bin : (Obj)&mx;
    if(inbox.count>100) {
        BOOL target=o==(Obj)&il ? ((moves<2 && i==0) || (moves==2 && i==inbox.count-1))
                                : (moves==1 && i==bin.count-1);
        if(!target) *m=(Obj)&other;
    }
    return 2; // Successful nonzero HRESULT from The Bat! 12.4.1
}
static HRESULT size(Obj o,int *s) {*s=strlen(raw);return S_OK;}
static HRESULT save(Obj o,IStream *s,int off,int n) {
    assert(!off && n==strlen(raw));
    if(o==(Obj)&other) {
        char alt[sizeof(raw)];
        memcpy(alt,raw,sizeof(raw));
        alt[7]='x';
        return IStream_Write(s,alt,n,NULL);
    }
    return IStream_Write(s,raw,n,NULL);
}
static HRESULT get_flags(Obj o,DWORD *value) {
    assert((o==(Obj)&in_bin || o==(Obj)&mx) && GetCurrentThreadId()==main_tid);
    *value=o==(Obj)&in_bin ? flags : src_flags;
    return S_OK;
}
static HRESULT set_flags(Obj o,DWORD on,DWORD off) {
    assert(o==(Obj)&in_bin && on==2 && !off && GetCurrentThreadId()==main_tid);
    writes++;
    if(flag_error==1) return E_FAIL;
    if(!flag_error) flags|=on;
    return S_OK;
}
static HRESULT move(Obj o,Obj dest) {
    assert(GetCurrentThreadId()==main_tid);
    if(dest==(Obj)&inbox) {
        assert(o==(Obj)&in_bin && moves==1 && bin.count==2 && writes==1 && flags==0x82);
        src_flags=flags;
        moves++; bin.count--; inbox.count++;
        return S_OK;
    }
    assert(o==(Obj)&mx && dest==(Obj)&bin);
    moves++;
    if(!fail) {inbox.count--; bin.count++; if(inbox.count>100) src_flags|=1;}
    return S_OK;
}
static DWORD WINAPI plugin_loader(void *unused) {
    assert(!TBP_SetCoreBridge((Obj)&cb));
    Request r={.mode=MOVE,.offset=1,.until=GetTickCount64()+9000};
    assert(sha(norm,sizeof(norm)-1,r.digest,0));
    assert(run(core,&r)==DENIED && moves==0);
    return 0;
}
int main(int argc,char **argv) {
    BYTE list_to[]="To: <a@b>, <c@d>";
    BYTE folded[]="To: <a@b>\n , <c@d>";
    BYTE named[]="To: Test <a@b>";
    assert(export_to(list_to,sizeof(list_to)-1)==sizeof(list_to)-1);
    assert(export_to(folded,sizeof(folded)-1)==sizeof(folded)-1);
    assert(export_to(named,sizeof(named)-1)==sizeof(named)-1);
    main_tid=GetCurrentThreadId();
    module=GetModuleHandleW(NULL);
    cv[1]=cv[2]=av[2]=fv[2]=lv[2]=mv[2]=ref;
    cv[7]=account_name; av[24]=folder; fv[25]=list; fv[28]=lv[3]=count;
    lv[4]=item; mv[18]=move; mv[21]=save; mv[28]=size;
    mv[22]=get_flags; mv[23]=set_flags;
    MSG wake;
    PeekMessageW(&wake,NULL,0,0,PM_NOREMOVE);
    HANDLE loader=CreateThread(NULL,0,plugin_loader,NULL,0,NULL);
    assert(loader && WaitForSingleObject(loader,5000)==WAIT_OBJECT_0);
    CloseHandle(loader);
    for(int attempt=0;attempt<100 && !endpoint;attempt++) {
        if(PeekMessageW(&wake,NULL,0,0,PM_REMOVE)) DispatchMessageW(&wake);
        Sleep(5);
    }
    if(!endpoint || bootstrap) fprintf(stderr,"initial=%lu owner=%lu bootstrap=%p endpoint=%p err=%lu\n",main_tid,owner_thread,(void*)bootstrap,(void*)endpoint,GetLastError());
    assert(endpoint && GetWindowThreadProcessId(endpoint,NULL)==main_tid && !bootstrap);
    if(argc==2 && !strcmp(argv[1],"--ipc")) {
        inbox.count=1539;
        assert(!TBP_MainWindowLoaded());
        for(int i=0;i<100 && !FindWindowExW(HWND_MESSAGE,NULL,CLASSNAME,NULL);i++) Sleep(10);
        puts("ready"); fflush(stdout);
        SetTimer(NULL,0,12000,NULL);
        MSG msg;
        while(GetMessageW(&msg,NULL,0,0)>0 && msg.message!=WM_TIMER) {
            DispatchMessageW(&msg);
        }
        TBP_Finalize();
        return moves==2 && writes==1 ? 0 : 1;
    }
    Request r={.mode=MOVE,.offset=1,.until=GetTickCount64()+9000};
    assert(dispatch(r)==DENIED);
    assert(run(core,&r)==STALE && !moves);
    assert(sha(norm,sizeof(norm)-1,r.digest,0));
    r.mode=CHECK;
    assert(run(core,&r)==MATCH && !moves && !writes);
    src_flags=0x83;
    assert(read_state((Obj)&mx)==DELETED_ENTRY);
    assert(run(core,&r)==STALE && !moves && !writes);
    src_flags=0x80;
    mv[23]=NULL;
    assert(run(core,&r)==ABI && !moves && !writes);
    mv[23]=set_flags;
    r.mode=MARK_PENDING;
    assert(run(core,&r)==DENIED && !writes);
    r.mode=MOVE;
    fail=1;
    assert(run(core,&r)==FOLDERS && !moves);
    fail=2;
    assert(run(core,&r)==UNCERTAIN && moves==1 && !writes);
    fail=0;
    assert(sha((BYTE*)&r,48,r.mac,1));
    assert(dispatch(r)==MOVED && moves==2 && inbox.count==2 && bin.count==2);
    assert(writes==1 && flags==0x82);
    assert(read_state((Obj)&in_bin)==READ_OK && writes==1);
    assert(dispatch(r)==DENIED && moves==2);
    assert(run(core,&r)==MOVED && writes==1); // already read
    flags=0x81;
    assert(!ensure_read((Obj)&in_bin,r.until) && writes==1);
    flags=0x80; flag_error=1;
    assert(read_state((Obj)&in_bin)==UNREAD && writes==1);
    assert(run(core,&r)==MOVED_READ_UNKNOWN && writes==2 && flags==0x80);
    flag_error=2;
    assert(!ensure_read((Obj)&in_bin,r.until) && writes==3); // success but no flag
    assert(!ensure_read((Obj)&in_bin,0) && writes==3);
    flag_error=0;
    inbox.count=3; bin.count=1; fail=2;
    assert(run(core,&r)==UNCERTAIN && writes==3);
    inbox.count--; bin.count++; // delayed folder update
    r.mode=MARK_PENDING;
    r.digest[0]^=1;
    assert(run(core,&r)==DENIED && writes==3);
    r.digest[0]^=1;
    assert(run(core,&r)==READ_OK && writes==4 && flags==0x82);
    assert(run(core,&r)==DENIED && writes==4);
    TBP_Finalize();
    puts("Mock bridge OK");
    return 0;
}
