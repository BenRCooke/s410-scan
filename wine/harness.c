// harness.exe -- drive Plustek scanapi_x64.dll under Wine, forwarding its USB I/O
// (usbscan.sys IOCTLs / ReadFile / WriteFile on the device handle) over TCP to
// usbbridge.py on the Linux side, which does the real transfers with pyusb and
// logs every packet.  The API call order (open, set parameters, start, read) follows
// what Plustek's WIA driver does.  The Plustek DLLs are NOT part of this project.
//
// usage: harness.exe <dlldir> info
//        harness.exe <dlldir> scan <color|gray> <dpi> <out.raw> [width_300ths] [height_300ths]
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <stdio.h>
#include <stdint.h>
#include <string.h>
#include <stdlib.h>

#define FAKE_DEV  ((HANDLE)(uintptr_t)0x51410001)
#define FAKE_INTR ((HANDLE)(uintptr_t)0x51410003)
static int is_fake(HANDLE h) { return h == FAKE_DEV || h == FAKE_INTR; }

static SOCKET g_sock = INVALID_SOCKET;
static CRITICAL_SECTION g_lock;

enum { OP_CTRL_OUT = 1, OP_CTRL_IN = 2, OP_BULK_IN = 3, OP_BULK_OUT = 4, OP_INTR_IN = 5,
       OP_LOG = 6, OP_DEVDESC = 8 };

static int sendall(const void *p, int n) {
    const char *c = p;
    while (n > 0) { int k = send(g_sock, c, n, 0); if (k <= 0) return -1; c += k; n -= k; }
    return 0;
}
static int recvall(void *p, int n) {
    char *c = p;
    while (n > 0) { int k = recv(g_sock, c, n, 0); if (k <= 0) return -1; c += k; n -= k; }
    return 0;
}
// Returns status (>=0 bytes transferred / OK, <0 error); reply data copied to out (max outcap).
static int bridge(uint32_t op, uint32_t a, uint32_t b, uint32_t c, uint32_t d, uint32_t e,
                  const void *payload, uint32_t plen, void *out, uint32_t outcap) {
    uint32_t hdr[7] = { op, a, b, c, d, e, plen };
    int32_t st = -1; uint32_t rlen = 0;
    EnterCriticalSection(&g_lock);
    if (sendall(hdr, sizeof hdr) || (plen && sendall(payload, plen)) ||
        recvall(&st, 4) || recvall(&rlen, 4)) { LeaveCriticalSection(&g_lock); return -1000; }
    char *tmp = rlen ? malloc(rlen) : NULL;
    if (rlen && recvall(tmp, rlen)) { free(tmp); LeaveCriticalSection(&g_lock); return -1000; }
    LeaveCriticalSection(&g_lock);
    if (rlen && out) memcpy(out, tmp, rlen < outcap ? rlen : outcap);
    free(tmp);
    return st;
}
static void blog(const char *fmt, ...) {
    char buf[1024]; va_list ap; va_start(ap, fmt); int n = vsnprintf(buf, sizeof buf, fmt, ap); va_end(ap);
    fputs(buf, stdout); fputc('\n', stdout); fflush(stdout);
    if (g_sock != INVALID_SOCKET) bridge(OP_LOG, 0, 0, 0, 0, 0, buf, n > 0 ? n : 0, NULL, 0);
}

// ---- overlapped completion helper -------------------------------------------------
static BOOL complete(LPOVERLAPPED ov, DWORD n, LPDWORD out, BOOL ok) {
    if (out) *out = n;
    if (ov) {
        ov->Internal = ok ? 0 : 0xC0000001; ov->InternalHigh = n;
        if (ov->hEvent) SetEvent(ov->hEvent);
    }
    if (!ok) SetLastError(ERROR_GEN_FAILURE);
    return ok;
}

#pragma pack(push, 1)
typedef struct { DWORD uOffset; DWORD uLength; PUCHAR pbyData; DWORD uIndex; } IO_BLOCK64;  // 0x18
typedef struct { DWORD uOffset; DWORD uLength; PUCHAR pbyData; DWORD uIndex;
                 UCHAR bRequest; UCHAR bmRequestType; UCHAR fTransferDirectionIn; } IO_BLOCK_EX64;
#pragma pack(pop)

// ---- hooked imports -------------------------------------------------------------------
static BOOL WINAPI h_DeviceIoControl(HANDLE h, DWORD code, LPVOID in, DWORD inl, LPVOID out, DWORD outl,
                                     LPDWORD ret, LPOVERLAPPED ov) {
    if (!is_fake(h)) return DeviceIoControl(h, code, in, inl, out, outl, ret, ov);
    switch (code) {
    case 0x8000200c: {  // IOCTL_READ_REGISTERS
        IO_BLOCK64 *b = in; UCHAR req = b->uLength > 1 ? 0x04 : 0x0C;
        int st = bridge(OP_CTRL_IN, 0xC0, req, b->uOffset, b->uIndex, b->uLength, NULL, 0, out, outl);
        return complete(ov, st < 0 ? 0 : (DWORD)st, ret, st >= 0);
    }
    case 0x80002010: {  // IOCTL_WRITE_REGISTERS
        IO_BLOCK64 *b = in; UCHAR req = b->uLength > 1 ? 0x04 : 0x0C;
        int st = bridge(OP_CTRL_OUT, 0x40, req, b->uOffset, b->uIndex, 0, b->pbyData, b->uLength, NULL, 0);
        return complete(ov, st < 0 ? 0 : b->uLength, ret, st >= 0);
    }
    case 0x80002024: {  // IOCTL_SEND_USB_REQUEST
        IO_BLOCK_EX64 *b = in; int st;
        if (b->fTransferDirectionIn)
            st = bridge(OP_CTRL_IN, b->bmRequestType | 0x80, b->bRequest, b->uOffset, b->uIndex, b->uLength, NULL, 0, out, outl);
        else
            st = bridge(OP_CTRL_OUT, b->bmRequestType & 0x7f, b->bRequest, b->uOffset, b->uIndex, 0, b->pbyData, b->uLength, NULL, 0);
        return complete(ov, st < 0 ? 0 : (DWORD)st, ret, st >= 0);
    }
    case 0x80002018: {  // IOCTL_GET_DEVICE_DESCRIPTOR -> {vid,pid,bcd,0}
        int st = bridge(OP_DEVDESC, 0, 0, 0, 0, 0, NULL, 0, out, outl);
        return complete(ov, 8, ret, st >= 0);
    }
    case 0x80002020: {  // IOCTL_GET_USB_DESCRIPTOR {type, index, lang}
        UCHAR *p = in; int st = bridge(OP_CTRL_IN, 0x80, 6, (p[0] << 8) | p[1], *(USHORT *)(p + 2), outl, NULL, 0, out, outl);
        return complete(ov, st < 0 ? 0 : (DWORD)st, ret, st >= 0);
    }
    case 0x80002008: {  // IOCTL_WAIT_ON_DEVICE_EVENT (interrupt EP, 1 byte)
        int st = bridge(OP_INTR_IN, 50, 0, 0, 0, outl ? outl : 1, NULL, 0, out, outl);
        if (st > 0) return complete(ov, st, ret, TRUE);
        SetLastError(ERROR_IO_PENDING);  // never signalled; caller times out and re-arms / CancelIo
        return FALSE;
    }
    case 0x80002004: case 0x8000201c: case 0x8000202c:  // CANCEL_IO, RESET_PIPE, SET_TIMEOUT
        blog("ioctl %08lx (ack)", code);
        return complete(ov, 0, ret, TRUE);
    default:
        blog("UNHANDLED ioctl %08lx inl=%lu outl=%lu", code, inl, outl);
        return complete(ov, 0, ret, FALSE);
    }
}
static BOOL WINAPI h_ReadFile(HANDLE h, LPVOID buf, DWORD n, LPDWORD rd, LPOVERLAPPED ov) {
    if (!is_fake(h)) return ReadFile(h, buf, n, rd, ov);
    int st = bridge(OP_BULK_IN, 20000, 0, 0, 0, n, NULL, 0, buf, n);
    return complete(ov, st < 0 ? 0 : (DWORD)st, rd, st >= 0);
}
static BOOL WINAPI h_WriteFile(HANDLE h, LPCVOID buf, DWORD n, LPDWORD wr, LPOVERLAPPED ov) {
    if (!is_fake(h)) return WriteFile(h, buf, n, wr, ov);
    int st = bridge(OP_BULK_OUT, 20000, 0, 0, 0, 0, buf, n, NULL, 0);
    return complete(ov, st < 0 ? 0 : n, wr, st >= 0);
}
static BOOL WINAPI h_GetOverlappedResult(HANDLE h, LPOVERLAPPED ov, LPDWORD n, BOOL wait) {
    if (!is_fake(h)) return GetOverlappedResult(h, ov, n, wait);
    if (n) *n = (DWORD)ov->InternalHigh;
    return ov->Internal == 0;
}
static BOOL WINAPI h_CancelIo(HANDLE h) { return is_fake(h) ? TRUE : CancelIo(h); }
static BOOL WINAPI h_CloseHandle(HANDLE h) { return is_fake(h) ? TRUE : CloseHandle(h); }
static BOOL WINAPI h_FlushFileBuffers(HANDLE h) { return is_fake(h) ? TRUE : FlushFileBuffers(h); }
static HANDLE WINAPI h_CreateFileA(LPCSTR p, DWORD a, DWORD s, LPSECURITY_ATTRIBUTES sa, DWORD c, DWORD f, HANDLE t) {
    if (p && (strstr(p, "Usbscan") || strstr(p, "usbscan") || strstr(p, "\\\\?\\usb"))) {
        size_t l = strlen(p);
        blog("CreateFileA(%s) -> fake", p);
        return (l > 2 && p[l - 2] == '\\' && p[l - 1] == '3') ? FAKE_INTR : FAKE_DEV;
    }
    return CreateFileA(p, a, s, sa, c, f, t);
}

// scanapi calls wsprintfA(buf, "%s\\3", devpath+4) to open the interrupt pipe;
// in the WIA flow devpath is NULL (pointer 0x4).  Substitute a usbscan-style path.
static int WINAPIV h_wsprintfA(LPSTR buf, LPCSTR fmt, ...) {
    va_list ap; va_start(ap, fmt);
    int n;
    if (fmt && !strcmp(fmt, "%s\\3")) {
        const char *p = va_arg(ap, const char *);
        if ((uintptr_t)p < 0x10000) p = "\\\\.\\Usbscan0";
        n = wsprintfA(buf, "%s\\3", p);
    } else {
        n = wvsprintfA(buf, fmt, ap);
    }
    va_end(ap);
    return n;
}

// ---- IAT patching ---------------------------------------------------------------------
static int patch_iat(HMODULE mod, const char *dll, const char *fn, void *repl) {
    BYTE *base = (BYTE *)mod;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)(base + ((IMAGE_DOS_HEADER *)base)->e_lfanew);
    IMAGE_DATA_DIRECTORY dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    for (IMAGE_IMPORT_DESCRIPTOR *d = (void *)(base + dir.VirtualAddress); d->Name; d++) {
        if (_stricmp((char *)(base + d->Name), dll)) continue;
        IMAGE_THUNK_DATA *names = (void *)(base + (d->OriginalFirstThunk ? d->OriginalFirstThunk : d->FirstThunk));
        IMAGE_THUNK_DATA *iat = (void *)(base + d->FirstThunk);
        for (; names->u1.AddressOfData; names++, iat++) {
            if (IMAGE_SNAP_BY_ORDINAL(names->u1.Ordinal)) continue;
            IMAGE_IMPORT_BY_NAME *ibn = (void *)(base + names->u1.AddressOfData);
            if (strcmp((char *)ibn->Name, fn)) continue;
            DWORD old; VirtualProtect(&iat->u1.Function, sizeof(void *), PAGE_READWRITE, &old);
            iat->u1.Function = (ULONG_PTR)repl;
            VirtualProtect(&iat->u1.Function, sizeof(void *), old, &old);
            return 1;
        }
    }
    return 0;
}

typedef void **(*GetTable_t)(void);
typedef int (*fn0)(void);
typedef int (*fnH)(HANDLE);
typedef int (*fnP)(void *);
typedef int (*fnI)(int);
typedef int (*fnIP)(int, void *);
typedef int (*fnPP)(void *, void *);
typedef int (*fnRead)(void *, unsigned, unsigned *);

static void hexdump(const char *tag, const void *p, int n) {
    char line[256]; int o = 0; const BYTE *b = p;
    o += sprintf(line + o, "%s:", tag);
    for (int i = 0; i < n && o < 240; i++) o += sprintf(line + o, " %02x", b[i]);
    blog("%s", line);
}

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: harness <dlldir> info|scan ...\n"); return 2; }
    InitializeCriticalSection(&g_lock);
    WSADATA w; WSAStartup(MAKEWORD(2, 2), &w);
    g_sock = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in sa = { .sin_family = AF_INET, .sin_port = htons(41410) };
    sa.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (connect(g_sock, (struct sockaddr *)&sa, sizeof sa)) { fprintf(stderr, "bridge connect failed\n"); return 1; }
    int one = 1; setsockopt(g_sock, IPPROTO_TCP, TCP_NODELAY, (char *)&one, sizeof one);

    SetDllDirectoryA(argv[1]);
    char path[MAX_PATH]; snprintf(path, sizeof path, "%s\\scanapi_x64.dll", argv[1]);
    HMODULE m = LoadLibraryA(path);
    if (!m) { blog("LoadLibrary(%s) failed %lu", path, GetLastError()); return 1; }
    struct { const char *dll, *fn; void *r; } hooks[] = {
        {"KERNEL32.dll", "DeviceIoControl", h_DeviceIoControl}, {"KERNEL32.dll", "ReadFile", h_ReadFile},
        {"KERNEL32.dll", "WriteFile", h_WriteFile}, {"KERNEL32.dll", "GetOverlappedResult", h_GetOverlappedResult},
        {"KERNEL32.dll", "CancelIo", h_CancelIo}, {"KERNEL32.dll", "CloseHandle", h_CloseHandle},
        {"KERNEL32.dll", "FlushFileBuffers", h_FlushFileBuffers}, {"KERNEL32.dll", "CreateFileA", h_CreateFileA},
        {"USER32.dll", "wsprintfA", h_wsprintfA},
    };
    for (unsigned i = 0; i < sizeof hooks / sizeof *hooks; i++)
        blog("hook %s!%s: %s", hooks[i].dll, hooks[i].fn, patch_iat(m, hooks[i].dll, hooks[i].fn, hooks[i].r) ? "ok" : "NOT FOUND");

    void **T = ((GetTable_t)GetProcAddress(m, "SCANAPI_GetFunctionTable"))();
    int r = ((fnH)T[41])(FAKE_DEV);                       // apiRegisterWia(handle)
    blog("apiRegisterWia -> %d", r);
    if (r) return 1;
    BYTE btn[16] = {0}; ((fnP)T[9])(btn); hexdump("buttons", btn, 16);
    void **caps = NULL; r = ((fnP)T[3])(&caps);
    blog("apiGetDeviceCapability -> %d caps=%p", r, (void *)caps);
    if (caps) for (int i = 0; i < 5; i++) {
        blog("caps[%d]=%p", i, caps[i]);
        if (caps[i]) hexdump("  ", caps[i], 0x60);
    }
    DWORD ext = 0; r = ((fnP)T[27])(&ext); blog("apiGetExtCapability -> %d ext=%08lx", r, ext);

    // Calibration, in the order Plustek's Calibrate.exe uses:
    // apiGetCalibrationInfo(1,&list) -> {u32 count; 6-byte entries, first u32 = mode}
    if (!strcmp(argv[2], "calinfo") || !strcmp(argv[2], "calibrate")) {
        BYTE *info = NULL;
        r = ((fnIP)T[25])(1, &info);
        blog("apiGetCalibrationInfo(1) -> %d info=%p", r, (void *)info);
        if (info) {
            DWORD cnt = *(DWORD *)info; blog("calibration entries: %lu", cnt);
            for (DWORD i = 0; i < cnt && i < 16; i++) hexdump("  entry", info + 4 + 6 * i, 6);
        }
        BYTE *info0 = NULL; r = ((fnIP)T[25])(0, &info0);
        blog("apiGetCalibrationInfo(0) -> %d info=%p", r, (void *)info0);
        if (info0) hexdump("  info0", info0, 32);
        if (!strcmp(argv[2], "calibrate") && argc >= 4) {
            int mode = atoi(argv[3]);
            blog("apiDoCalibration(%d) ...", mode);
            r = ((fnI)T[24])(mode);
            blog("apiDoCalibration(%d) -> %d", mode, r);
        }
    }

    if (!strcmp(argv[2], "scan") && argc >= 5) {
        int color = !strcmp(argv[3], "color"); unsigned dpi = atoi(argv[4]);
        const char *outp = argc > 5 ? argv[5] : "scan.raw";
        double wid = argc > 6 ? atof(argv[6]) : 8.5 * 300, hei = argc > 7 ? atof(argv[7]) : 11.0 * 300;
        BYTE *B = calloc(1, 0x1000);
        // parameters as the WIA driver sets them for WIA_CATEGORY_FEEDER; this device only fills
        // caps slot 4 (+0x20), which WIA maps to source mode 4 and flags 0x10000.
        int src = 4; DWORD flags = 0x10000 | 1;
        if (getenv("S410_SRC")) src = atoi(getenv("S410_SRC"));
        if (getenv("S410_FLAGS")) flags = strtoul(getenv("S410_FLAGS"), NULL, 0);
        int capi = src == 3 ? 3 : 4;
        *(USHORT *)(B + 0x75c) |= 4;
        *(DWORD *)(B + 0x7ad) = src; *(DWORD *)(B + 0x800) = src; *(DWORD *)(B + 0x804) = src;
        *(DWORD *)(B + 0x7b5) = color ? 2 : 1;
        *(USHORT *)(B + 0x7b9) = 8;
        *(DWORD *)(B + 0x7bb) = dpi; *(DWORD *)(B + 0x7bf) = dpi;
        double x = 0;
        if (caps && caps[capi]) {
            double maxw = *(double *)((BYTE *)caps[capi] + 0x54) * 300.0;
            blog("caps[%d] flags=%08lx max width %.1f/300in", capi, *(DWORD *)((BYTE *)caps[capi] + 4), maxw);
            if (maxw > 0 && wid > maxw) wid = maxw;
            if (((((BYTE *)caps[capi])[4] & 0x18) == 8) && wid < maxw) x = (maxw - wid) * 0.5;
        }
        *(double *)(B + 0x7c3) = x; *(double *)(B + 0x7cb) = 0;
        *(double *)(B + 0x7d3) = wid; *(double *)(B + 0x7db) = hei;
        *(BYTE *)(B + 0x7e7) = 2;
        *(DWORD *)(B + 0x77a) = flags;
        blog("params: src=%d flags=%08lx dpi=%u color=%d x=%.1f w=%.1f h=%.1f", src, flags, dpi, color, x, wid, hei);
        *(void **)(B + 0x772) = B + 0x7ad;

        ((fnI)T[39])(1);                                   // apiEndScan(1) (reset), as WIA does
        r = ((fnIP)T[4])(src, B + 0x75c);
        blog("apiSetScanParam(%d) -> %d status76e=%d", src, r, *(int *)(B + 0x76e));
        hexdump("param block 0x75c", B + 0x75c, 0x50);
        r = ((fnPP)T[5])(B + 0x7ad, B + 0x7ec);
        DWORD pw = *(DWORD *)(B + 0x7ec), bpl = *(DWORD *)(B + 0x7f0), lines = *(DWORD *)(B + 0x7f4);
        blog("apiGetImageLayout -> %d width=%lu bpl=%lu lines=%lu", r, pw, bpl, lines);
        if (!bpl) return 1;
        r = ((fnP)T[6])(B + 0x772);
        blog("apiStartScan -> %d", r);
        if (r) { ((fnI)T[39])(1); ((fn0)T[42])(); return 1; }
        FILE *f = fopen(outp, "wb");
        unsigned chunk_lines = 0x40000 / bpl; if (chunk_lines > lines) chunk_lines = lines;
        BYTE *buf = malloc(chunk_lines * bpl); unsigned total = 0;
        while (total < lines) {
            unsigned got = 0;
            r = ((fnRead)T[7])(buf, chunk_lines * bpl, &got);
            if (got) fwrite(buf, bpl, got, f);
            total += got;
            blog("apiRead -> %d lines=%u total=%u", r, got, total);
            if (r == 2 || r == 6 || (r != 0 && !got)) break;
        }
        fclose(f);
        blog("SCAN DONE width=%lu bpl=%lu lines=%u color=%d dpi=%u file=%s", pw, bpl, total, color, dpi, outp);
        ((fn0)T[8])();                                     // apiStopScan
        ((fnI)T[39])(1);
    }
    r = ((fn0)T[42])();                                    // apiUnregisterWia
    blog("apiUnregisterWia -> %d", r);
    return 0;
}
