/* SPDX-License-Identifier: GPL-3.0-only */
/* VSH one-shot pattern from ge-bench's autoboot helper; ISO/CSO loadexec
 * sequence follows VitaXMB's PSP launcher (dekiller82, GPL-3.0), adapted
 * here for a VSH plugin and a separate game-side acknowledgement. */
#include <pspkernel.h>
#include <pspinit.h>
#include <pspdisplay.h>
#include <pspumd.h>
#include <psploadexec_kernel.h>
#include <systemctrl.h>
#include <systemctrl_se.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

PSP_MODULE_INFO("VitaCtlPspLaunch", 0x1000, 1, 0);
PSP_NO_CREATE_MAIN_THREAD();

#define PREFIX "ms0:/seplugins/vitactl-psp."
static char request[256];

static unsigned char lower(unsigned char c) { return c >= 'A' && c <= 'Z' ? c + ('a' - 'A') : c; }
static int equal(const char *a, const char *b) {
    while (*a && lower(*a) == lower(*b)) { ++a; ++b; }
    return lower(*a) == lower(*b);
}

static int take(const char *file) {
    int fd = sceIoOpen(file, PSP_O_RDONLY, 0);
    if (fd < 0) return 0;
    int n = sceIoRead(fd, request, sizeof(request));
    sceIoClose(fd);
    if (n < 20 || n >= (int)sizeof(request) || request[16] != '\n' || request[n-1] != '\n') return 0;
    for (int i = 0; i < 16; ++i)
        if (!strchr("0123456789abcdef", request[i]) || !request[i]) return 0;
    request[--n] = 0;
    const char *path = request + 17;
    for (int i = 17; i < n; ++i)
        if (request[i] < ' ' || request[i] > '~' || (strchr("\\,:|", request[i]) && i != 20)) return 0;
    if (strstr(path, "//") || strstr(path, "/../") || strstr(path, "/./")) return 0;
    if (!strncmp(path, "ms0:/ISO/", 9) && strlen(path) > 13 &&
        (equal(path + strlen(path) - 4, ".iso") || equal(path + strlen(path) - 4, ".cso"))) return 1;
    if (!strncmp(path, "ms0:/PSP/GAME/", 14) && strlen(path) > 23 &&
        equal(path + strlen(path) - 10, "/EBOOT.PBP")) return 2;
    return 0;
}

static void mark(const char *state, int error) {
    char line[80];
    int n = snprintf(line, sizeof(line), "%.16s\t%s\t%d\n", request, state, error);
    int fd = sceIoOpen(PREFIX "status", PSP_O_WRONLY | PSP_O_CREAT | PSP_O_TRUNC, 0666);
    if (fd < 0) return;
    sceIoWrite(fd, line, n);
    sceIoClose(fd);
}

static int pbp_type(const char *path) {
    uint32_t header[10];
    char magic[8];
    int fd = sceIoOpen(path, PSP_O_RDONLY, 0);
    if (fd < 0) return -1;
    int n = sceIoRead(fd, header, sizeof(header));
    int type = -1;
    if (n == sizeof(header) && header[0] == 0x50425000 && header[9] >= sizeof(header) &&
        sceIoLseek(fd, header[9], PSP_SEEK_SET) == header[9]) {
        n = sceIoRead(fd, magic, sizeof(magic));
        if (n != 8 || (memcmp(magic, "PSISOIMG", 8) && memcmp(magic, "PSTITLEI", 8)))
            type = PSP_INIT_APITYPE_MS2;
    }
    sceIoClose(fd);
    return type;
}

static int run(SceSize size, void *arg) {
    (void)size;
    (void)arg;
    if (sceKernelInitKeyConfig() == PSP_INIT_KEYCONFIG_VSH) {
        int kind = take(PREFIX "request");
        if (!kind || sceIoRename(PREFIX "request", PREFIX "claimed") < 0) return 0;
        mark("claimed", 0);
        for (int i = 0; !sceKernelFindModuleByName("vsh_module"); ++i) {
            if (i == 100) { mark("failed", -1); return 0; }
            sceKernelDelayThread(100000);
        }
        /* Module presence alone isn't readiness; let the PSP shell finish booting. */
        sceKernelDelayThread(4000000);
        char *path = request + 17;
        char *target = path;
        SceKernelLoadExecVSHParam param = {0};
        param.size = sizeof(param);
        param.key = "game";
        int type;
        if (kind == 1) {
            int rc = sctrlSEMountUmdFromFile(path, 0, 0);
            if (rc < 0) { mark("failed", rc); return 0; }
            sctrlSESetDiscType(PSP_UMD_TYPE_GAME);
            sctrlSESetBootConfFileIndex(MODE_INFERNO);
            target = "disc0:/PSP_GAME/SYSDIR/EBOOT.BIN";
            param.key = "umdemu";
            type = PSP_INIT_APITYPE_UMD_EMU_MS1;
        } else {
            type = pbp_type(path);
            if (type < 0) { mark("failed", type); return 0; }
        }
        param.argp = target;
        param.args = strlen(target) + 1;
        if (take(PREFIX "claimed") != kind) return 0;
        mark("loadexec", type);
        int rc = sctrlKernelLoadExecVSHWithApitype(type, target, &param);
        mark("failed", rc);
    } else if (sceKernelInitKeyConfig() == PSP_INIT_KEYCONFIG_GAME) {
        int kind = take(PREFIX "claimed");
        if (!kind) return 0;
        const char *actual = kind == 1 ? sctrlSEGetUmdFile() : sceKernelInitFileName();
        if (!actual || !equal(actual, request + 17)) { mark("wrong-game", -1); return 0; }
        /* An early GAME mode may be followed immediately by a return to the XMB. */
        mark("game-boot", 0);
        sceKernelDelayThread(5000000);
        if (take(PREFIX "claimed") == kind && sceKernelInitKeyConfig() == PSP_INIT_KEYCONFIG_GAME)
            mark("game", 0);
    }
    return 0;
}

int module_start(SceSize size, void *arg) {
    (void)size;
    (void)arg;
    int thid = sceKernelCreateThread("VitaCtlPspLaunch", run, 0x24, 0x1800, 0, NULL);
    if (thid < 0) return 1;
    if (sceKernelStartThread(thid, 0, NULL) < 0) { sceKernelDeleteThread(thid); return 1; }
    return 0;
}
