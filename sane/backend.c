/* SANE DLL backend for the single-page s410 worker protocol. */
#define _POSIX_C_SOURCE 200809L
#include <sane/sane.h>
#include <sane/saneopts.h>
#include <errno.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <unistd.h>

#ifndef S410_WORKER
#define S410_WORKER "/usr/local/libexec/s410-worker"
#endif
/* sane_cancel may be called from a frontend signal handler. */
_Static_assert(ATOMIC_BOOL_LOCK_FREE == 2, "Cancellation needs lock-free atomics");
#define MAX_RASTER ((size_t)512 * 1024 * 1024)
enum { OPT_COUNT, OPT_MODE, OPT_DPI, OPT_PAGE, OPT_SOURCE, NOPT };
typedef struct {
 SANE_Option_Descriptor opt[NOPT];
 char mode[8], page[8]; SANE_Word dpi;
 SANE_Parameters params; unsigned char *data; size_t size, pos; int scanning, active;
 atomic_bool cancelled;
 pthread_mutex_t lock;
} Handle;
static const SANE_String_Const modes[] = {"Color", "Gray", "Lineart", NULL};
static const SANE_String_Const pages[] = {"Auto", "A4", "Letter", "Legal", NULL};
static const SANE_String_Const sources[] = {"ADF", NULL};
static const SANE_Word dpis[] = {4, 150, 200, 300, 600};
static const SANE_Device device = {"s410", "Plustek", "MobileOffice S410 Plus", "sheetfed scanner"};
static const SANE_Device *devices[] = { &device, NULL };

/* No shell, no signals: even error paths let an in-flight capture finish. */
static pid_t spawn(char *const argv[], int *fd) {
 int p[2]; pid_t pid;
 if (pipe(p) < 0) return -1;
 pid = fork();
 if (pid == 0) {
  close(p[0]); if (dup2(p[1], STDOUT_FILENO) < 0) _exit(127);
  if (p[1] != STDOUT_FILENO) close(p[1]);
  execv(S410_WORKER, argv); _exit(127);
 }
 close(p[1]); if (pid < 0) { close(p[0]); return -1; } *fd = p[0]; return pid;
}
static ssize_t rd(int fd, void *buf, size_t n) { ssize_t r; do { r=read(fd,buf,n); } while (r<0 && errno==EINTR); return r; }
static int reap(pid_t pid) { int st; pid_t r; do { r=waitpid(pid,&st,0); } while(r<0 && errno==EINTR); return r==pid && WIFEXITED(st) ? WEXITSTATUS(st) : -1; }
static void drain(int fd) { char b[8192]; while(rd(fd,b,sizeof b)>0) {} close(fd); }
static int present(void) {
 int fd, status; char *args[] = { S410_WORKER, "present", NULL }; pid_t p=spawn(args,&fd);
 if(p<0) return 0;
 drain(fd); status=reap(p); return status==0;
}
static int contains(const SANE_String_Const *list, const char *s) { for(;*list;list++) if(!strcmp(*list,s)) return 1; return 0; }
static void string_opt(SANE_Option_Descriptor *o, const char *name, const char *title, SANE_Int size, const SANE_String_Const *list) {
 o->name=name; o->title=title; o->desc=title; o->type=SANE_TYPE_STRING; o->unit=SANE_UNIT_NONE; o->size=size;
 o->cap=SANE_CAP_SOFT_SELECT|SANE_CAP_SOFT_DETECT; o->constraint_type=SANE_CONSTRAINT_STRING_LIST; o->constraint.string_list=list;
}
SANE_Status sane_s410_init(SANE_Int *version, SANE_Auth_Callback auth) { (void)auth; if(version) *version=SANE_VERSION_CODE(SANE_CURRENT_MAJOR,0,1); return SANE_STATUS_GOOD; }
void sane_s410_exit(void) {}
SANE_Status sane_s410_get_devices(const SANE_Device ***list, SANE_Bool local) { static const SANE_Device *empty[]={NULL}; (void)local; if(!list) return SANE_STATUS_INVAL; *list=present()?devices:empty; return SANE_STATUS_GOOD; }
SANE_Status sane_s410_open(SANE_String_Const name, SANE_Handle *out) {
 Handle *h; SANE_Option_Descriptor *o;
 if(!out || !name || (*name && strcmp(name,"s410"))) return SANE_STATUS_INVAL;
 if(!present()) return SANE_STATUS_INVAL;
 h=calloc(1,sizeof *h); if(!h) return SANE_STATUS_NO_MEM;
 atomic_init(&h->cancelled, false);
 if(pthread_mutex_init(&h->lock,NULL)!=0) { free(h); return SANE_STATUS_NO_MEM; }
 strcpy(h->mode,"Color"); strcpy(h->page,"Auto"); h->dpi=300;
 o=&h->opt[OPT_COUNT]; o->name=SANE_NAME_NUM_OPTIONS; o->title="Number of options"; o->desc=o->title; o->type=SANE_TYPE_INT; o->size=sizeof(SANE_Word); o->cap=SANE_CAP_SOFT_DETECT;
 string_opt(&h->opt[OPT_MODE],SANE_NAME_SCAN_MODE,SANE_TITLE_SCAN_MODE,sizeof h->mode,modes);
 o=&h->opt[OPT_DPI]; o->name=SANE_NAME_SCAN_RESOLUTION; o->title=SANE_TITLE_SCAN_RESOLUTION; o->desc=o->title; o->type=SANE_TYPE_INT; o->unit=SANE_UNIT_DPI; o->size=sizeof(SANE_Word); o->cap=SANE_CAP_SOFT_SELECT|SANE_CAP_SOFT_DETECT; o->constraint_type=SANE_CONSTRAINT_WORD_LIST; o->constraint.word_list=dpis;
 string_opt(&h->opt[OPT_PAGE],"page-size","Page size",sizeof h->page,pages);
 string_opt(&h->opt[OPT_SOURCE],SANE_NAME_SCAN_SOURCE,SANE_TITLE_SCAN_SOURCE,4,sources);
 *out=h; return SANE_STATUS_GOOD;
}
void sane_s410_close(SANE_Handle handle) { Handle *h=handle; if(h) { free(h->data); pthread_mutex_destroy(&h->lock); free(h); } }
const SANE_Option_Descriptor *sane_s410_get_option_descriptor(SANE_Handle handle, SANE_Int n) { Handle *h=handle; return h && n>=0 && n<NOPT ? &h->opt[n] : NULL; }
SANE_Status sane_s410_control_option(SANE_Handle handle, SANE_Int n, SANE_Action action, void *value, SANE_Int *info) {
 Handle *h=handle; const char *s; if(info) *info=0;
 if(!h || !value || n<0 || n>=NOPT) return SANE_STATUS_INVAL;
 if(action==SANE_ACTION_GET_VALUE) { switch(n) { case OPT_COUNT: *(SANE_Word*)value=NOPT; break; case OPT_MODE: strcpy(value,h->mode); break; case OPT_DPI: *(SANE_Word*)value=h->dpi; break; case OPT_PAGE: strcpy(value,h->page); break; case OPT_SOURCE: strcpy(value,"ADF"); break; } return SANE_STATUS_GOOD; }
 if(action!=SANE_ACTION_SET_VALUE || n==OPT_COUNT) return SANE_STATUS_INVAL;
 if(h->active || (h->scanning && !atomic_load(&h->cancelled))) return SANE_STATUS_DEVICE_BUSY;
 if(n==OPT_DPI) { SANE_Word v=*(SANE_Word*)value; if(v!=150 && v!=200 && v!=300 && v!=600) return SANE_STATUS_INVAL; h->dpi=v; }
 else { s=value; if(!memchr(s,0,(size_t)h->opt[n].size)) return SANE_STATUS_INVAL; if(n==OPT_MODE) { if(!contains(modes,s)) return SANE_STATUS_INVAL; strcpy(h->mode,s); } else if(n==OPT_PAGE) { if(!contains(pages,s)) return SANE_STATUS_INVAL; strcpy(h->page,s); } else if(!contains(sources,s)) return SANE_STATUS_INVAL; }
 if(info) *info=SANE_INFO_RELOAD_PARAMS;
 return SANE_STATUS_GOOD;
}
SANE_Status sane_s410_get_parameters(SANE_Handle handle, SANE_Parameters *p) {
 Handle *h=handle; if(!h||!p) return SANE_STATUS_INVAL;
 if(h->scanning && !atomic_load(&h->cancelled)) *p=h->params;
 else { memset(p,0,sizeof *p); p->format=!strcmp(h->mode,"Color")?SANE_FRAME_RGB:SANE_FRAME_GRAY; p->last_frame=SANE_TRUE; p->depth=!strcmp(h->mode,"Lineart")?1:8; p->pixels_per_line=-1; p->lines=-1; p->bytes_per_line=-1; }
 return SANE_STATUS_GOOD;
}
SANE_Status sane_s410_start(SANE_Handle handle) {
 Handle *h=handle; int fd, status, width=0,height=0,n=0; char dpi[16], line[128]; size_t i=0, bytes=0, got=0; ssize_t r; pid_t pid; unsigned char extra, *raster=NULL; SANE_Status result=SANE_STATUS_IO_ERROR;
 if(!h) return SANE_STATUS_INVAL;
 pthread_mutex_lock(&h->lock);
 if(h->active || (h->scanning && !atomic_load(&h->cancelled))) { pthread_mutex_unlock(&h->lock); return SANE_STATUS_DEVICE_BUSY; }
 atomic_store(&h->cancelled, false);
 h->active=1; h->scanning=0;
 free(h->data); h->data=NULL; h->size=h->pos=0;
 pthread_mutex_unlock(&h->lock);
 snprintf(dpi,sizeof dpi,"%d",(int)h->dpi);
 { char *args[]={S410_WORKER,"scan",h->mode,dpi,h->page,NULL}; pid=spawn(args,&fd); }
 if(pid<0) { pthread_mutex_lock(&h->lock); h->active=0; pthread_mutex_unlock(&h->lock); return SANE_STATUS_IO_ERROR; }
 while(i<sizeof line-1 && (r=rd(fd,line+i,1))==1) { if(line[i++]=='\n') break; }
 line[i]=0;
 if(i && line[i-1]=='\n' && !strncmp(line,"ERROR ",6)) {
  if(!strcmp(line,"ERROR no-docs\n")) result=SANE_STATUS_NO_DOCS;
  else if(!strcmp(line,"ERROR busy\n")) result=SANE_STATUS_DEVICE_BUSY;
  else if(!strcmp(line,"ERROR access\n")) result=SANE_STATUS_ACCESS_DENIED;
  else result=SANE_STATUS_IO_ERROR;
  /* Errors must have no raster. */
  r=rd(fd,&extra,1); if(r!=0) result=SANE_STATUS_IO_ERROR;
 } else if(i && line[i-1]=='\n' && sscanf(line,"OK %d %d%n",&width,&height,&n)==2 && n>0 && line[n]=='\n' && line[n+1]=='\0' && width>0 && height>0) {
  size_t row; int depth=!strcmp(h->mode,"Lineart")?1:8; int color=!strcmp(h->mode,"Color");
  row=depth==1 ? ((size_t)width+7)/8 : (size_t)width*(color?3u:1u);
  if(row<=INT_MAX && (size_t)height<=MAX_RASTER/row) {
   bytes=row*(size_t)height; raster=malloc(bytes);
   if(!raster) result=SANE_STATUS_NO_MEM;
   else {
    while(got<bytes && (r=rd(fd,raster+got,bytes-got))>0) got+=(size_t)r;
    if(got==bytes && rd(fd,&extra,1)==0) {
     h->params=(SANE_Parameters){color?SANE_FRAME_RGB:SANE_FRAME_GRAY,SANE_TRUE,(SANE_Int)row,width,height,depth}; result=SANE_STATUS_GOOD;
    }
   }
  }
 }
 drain(fd); status=reap(pid); if(status!=0 && result==SANE_STATUS_GOOD) result=SANE_STATUS_IO_ERROR;
 pthread_mutex_lock(&h->lock);
 if(atomic_load(&h->cancelled)) result=SANE_STATUS_CANCELLED;
 if(result==SANE_STATUS_GOOD) { h->data=raster; h->size=bytes; h->pos=0; h->scanning=1; } else free(raster);
 h->active=0;
 pthread_mutex_unlock(&h->lock);
 return result;
}
SANE_Status sane_s410_read(SANE_Handle handle, SANE_Byte *data, SANE_Int max, SANE_Int *len) {
 Handle *h=handle; size_t n; if(!h || !len || max<0 || (max && !data)) return SANE_STATUS_INVAL; *len=0;
 pthread_mutex_lock(&h->lock);
 if(!h->scanning || atomic_load(&h->cancelled)) {
  h->scanning=0; free(h->data); h->data=NULL; h->size=h->pos=0;
  pthread_mutex_unlock(&h->lock); return SANE_STATUS_CANCELLED;
 }
 if(h->pos==h->size) { h->scanning=0; free(h->data); h->data=NULL; pthread_mutex_unlock(&h->lock); return SANE_STATUS_EOF; }
 n=h->size-h->pos; if(n>(size_t)max) n=(size_t)max; if(n) memcpy(data,h->data+h->pos,n); h->pos+=n; *len=(SANE_Int)n; pthread_mutex_unlock(&h->lock); return SANE_STATUS_GOOD;
}
void sane_s410_cancel(SANE_Handle handle) { Handle *h=handle; if(h) atomic_store(&h->cancelled, true); }
SANE_Status sane_s410_set_io_mode(SANE_Handle handle, SANE_Bool nonblocking) { if(!handle) return SANE_STATUS_INVAL; return nonblocking?SANE_STATUS_UNSUPPORTED:SANE_STATUS_GOOD; }
SANE_Status sane_s410_get_select_fd(SANE_Handle handle, SANE_Int *fd) { (void)fd; return handle?SANE_STATUS_UNSUPPORTED:SANE_STATUS_INVAL; }
