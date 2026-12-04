#!/bin/sh
# Integration test against the real SANE DLL loader and scanimage, no USB.
set -eu
SDK=${SANE_SDK:-/usr}   # or an extracted Arch sane package's usr directory
CC=${CC:-cc}
BASE=${S410_TEST_TMPDIR:-${TMPDIR:-/tmp}}
mkdir -p "$BASE"
T=$(mktemp -d "$BASE/s410-sane-test.XXXXXXXX")
trap 'rm -rf "$T"' EXIT HUP INT TERM
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mkdir -p "$T/config" "$T/lib"
printf 's410\n' > "$T/config/dll.conf"
cat > "$T/worker" <<'PY'
#!/usr/bin/env python3
import os, sys
if sys.argv[1] == 'present':
    sys.exit(1 if os.environ.get('FAKE_ABSENT') else 0)
assert sys.argv[1] == 'scan' and len(sys.argv) == 5
mode, dpi, page = sys.argv[2:]
if os.environ.get('FAKE_MARK'):
    import time
    open(os.environ['FAKE_MARK'] + '.started', 'w').close()
    time.sleep(0.5)
    open(os.environ['FAKE_MARK'] + '.finished', 'w').close()
assert mode in ('Color', 'Gray', 'Lineart') and dpi in ('150','200','300','600') and page in ('Auto','A4','Letter','Legal')
if os.environ.get('FAKE_ERROR'):
    sys.stdout.buffer.write(('ERROR ' + os.environ['FAKE_ERROR'] + '\n').encode()); sys.exit(0)
size = {'Color': 18, 'Gray': 6, 'Lineart': 2}[mode]
data = bytes(range(size)) if mode != 'Lineart' else b'\x80\x40'
out = b'OK 3 2\n' + data
if os.environ.get('FAKE_SHORT'): out = out[:-1]
if os.environ.get('FAKE_EXTRA'): out += b'x'
sys.stdout.buffer.write(out)
PY
chmod +x "$T/worker"
"$CC" -std=c11 -Wall -Wextra -Werror -pthread -fPIC -shared -I"$SDK/include" -DS410_WORKER="\"$T/worker\"" "$HERE/backend.c" -o "$T/lib/libsane-s410.so.1"
export SANE_CONFIG_DIR="$T/config" LD_LIBRARY_PATH="$T/lib:$SDK/lib:$SDK/lib/sane${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
SCANIMAGE="$SDK/bin/scanimage"
"$SCANIMAGE" -L > "$T/list"
grep -q 's410' "$T/list"
FAKE_ABSENT=1 "$SCANIMAGE" -L > "$T/absent"
! grep -q 'device.*s410' "$T/absent"
for mode in Color Gray Lineart; do
 "$SCANIMAGE" -d s410:s410 --mode "$mode" --resolution 200 --page-size A4 --format=pnm > "$T/$mode.pnm"
done
python3 - "$T" <<'PY'
import pathlib,sys
p=pathlib.Path(sys.argv[1])
for mode, magic, data in [('Color', b'P6', bytes(range(18))), ('Gray', b'P5', bytes(range(6))), ('Lineart', b'P4', b'\x80\x40')]:
    b=(p/(mode+'.pnm')).read_bytes()
    assert b.startswith(magic+b'\n'), (mode,b)
    assert b.endswith(data), (mode,b)
print('scanimage: discovery, absence and exact RGB/gray/lineart raster passed')
PY
# Direct client reaches the same real DLL loader to check low-level SANE states.
cat > "$T/client.c" <<'C'
#include <sane/sane.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
#include <unistd.h>
#define CHECK(x) do { if (!(x)) { fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); return 1; } } while(0)
static void *start_thread(void *h) { return (void *)(long)sane_start(h); }
int main(void) {
 SANE_Handle h; SANE_Int ver,n,info; SANE_Byte b[4]; SANE_Parameters p; SANE_Word dpi; SANE_Status s; char mode[8]; int j, total;
 pthread_t thread; void *result; char marker[1024]; struct timespec delay={0,10000000};
 CHECK(sane_init(&ver,NULL)==SANE_STATUS_GOOD); CHECK(sane_open("s410:s410",&h)==SANE_STATUS_GOOD);
 CHECK(sane_control_option(h,0,SANE_ACTION_GET_VALUE,&n,NULL)==SANE_STATUS_GOOD && n==5);
 dpi=123; CHECK(sane_control_option(h,2,SANE_ACTION_SET_VALUE,&dpi,&info)==SANE_STATUS_INVAL);
 strcpy(mode,"Invalid"); CHECK(sane_control_option(h,1,SANE_ACTION_SET_VALUE,mode,&info)==SANE_STATUS_INVAL);
 for(j=0;j<2;j++) { CHECK(sane_start(h)==SANE_STATUS_GOOD); CHECK(sane_get_parameters(h,&p)==SANE_STATUS_GOOD && p.pixels_per_line==3 && p.lines==2 && p.bytes_per_line==9 && p.depth==8); total=0; do { s=sane_read(h,b,sizeof b,&n); if(s==SANE_STATUS_GOOD) { CHECK(n>0 && n<=4); for(int i=0;i<n;i++) CHECK(b[i]==total++); } } while(s==SANE_STATUS_GOOD); CHECK(s==SANE_STATUS_EOF && total==18); }
 CHECK(sane_start(h)==SANE_STATUS_GOOD); sane_cancel(h); CHECK(sane_read(h,b,4,&n)==SANE_STATUS_CANCELLED); CHECK(sane_start(h)==SANE_STATUS_GOOD); sane_cancel(h);
 setenv("FAKE_ERROR","no-docs",1); CHECK(sane_start(h)==SANE_STATUS_NO_DOCS);
 setenv("FAKE_ERROR","busy",1); CHECK(sane_start(h)==SANE_STATUS_DEVICE_BUSY);
 setenv("FAKE_ERROR","access",1); CHECK(sane_start(h)==SANE_STATUS_ACCESS_DENIED);
 setenv("FAKE_ERROR","io",1); CHECK(sane_start(h)==SANE_STATUS_IO_ERROR); unsetenv("FAKE_ERROR");
 setenv("FAKE_SHORT","1",1); CHECK(sane_start(h)==SANE_STATUS_IO_ERROR); unsetenv("FAKE_SHORT");
 setenv("FAKE_EXTRA","1",1); CHECK(sane_start(h)==SANE_STATUS_IO_ERROR); unsetenv("FAKE_EXTRA");
 CHECK(setenv("FAKE_MARK",getenv("TEST_MARK"),1)==0); CHECK(pthread_create(&thread,NULL,start_thread,h)==0);
 snprintf(marker,sizeof marker,"%s.started",getenv("FAKE_MARK"));
 for(j=0;j<300 && access(marker,F_OK)!=0;j++) nanosleep(&delay,NULL);
 CHECK(access(marker,F_OK)==0); sane_cancel(h); CHECK(pthread_join(thread,&result)==0);
 CHECK((SANE_Status)(long)result==SANE_STATUS_CANCELLED);
 snprintf(marker,sizeof marker,"%s.finished",getenv("FAKE_MARK")); CHECK(access(marker,F_OK)==0);
 sane_close(h); sane_exit(); puts("SANE API: options, repeated pages, EOF, cancel, errors and malformed lengths passed"); return 0;
}
C
"$CC" -std=c11 -D_POSIX_C_SOURCE=200809L -Wall -Wextra -Werror -pthread -I"$SDK/include" "$T/client.c" -L"$SDK/lib" -lsane -o "$T/client"
TEST_MARK="$T/capture" "$T/client"
