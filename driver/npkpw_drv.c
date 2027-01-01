/* The helper that speaks with PipeWire. npkaudio starts it through Nitpick's bridge (sdk/npkdrv.h) and puts samples into a
 * ring in shared memory; PipeWire's own thread takes them out of it here, whenever the sound card needs some. When this
 * process crashes or hangs, the program that started it goes on without sound and starts another one.
 *
 * Everything that the program says is checked once, when the stream is opened; everything that stands in the ring is only
 * sound. What the program reads of this side it doesn't trust, either (src/backends/pipewire_shm_client.npk). */
#include <npkdrv.h>

#include <errno.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/futex.h>
#include <linux/seccomp.h>
#include <pipewire/pipewire.h>
#include <spa/param/audio/format-utils.h>
#include <spa/utils/result.h>
#include <stdbool.h>
#include <stddef.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <time.h>

/* Where things stand in the shared region, in words of 8 bytes; npkaudio has the same numbers */
enum {
    MAGIC_AT = 0, FRAMES_AT = 1, RATE_AT = 2, WRITTEN_AT = 8, READ_AT = 16, BELL_AT = 24, STATE_AT = 32,
    CLOCK_AT = 40, GAPS_AT = 48, RING_AT = 512
};
#define MAGIC INT64_C(0x4E504B4155443032) /* "NPKAUD02" */
enum { CONNECTING = 1, PLAYING = 2, PAUSED = 3, FAILED = 4 };

static const char *const INTERFACE[] = {
    "npkpw_open=int64(uint8[],uint8[],uint8[],int64)",
    "npkpw_active=int64(int64)",
    "npkpw_sinks=int64(int64,int64)",
    NULL,
};

static struct {
    npkdrv bridge;
    _Atomic int64_t *shared;
    int64_t frames, rate;
    struct pw_thread_loop *loop;
    struct pw_context *context;
    struct pw_core *core;
    struct spa_hook core_listener;
    struct pw_stream *stream;
    struct spa_hook stream_listener;
    _Atomic bool begun;
    /* the list of loudspeakers */
    struct pw_registry *registry;
    struct spa_hook registry_listener;
    char *list;
    size_t list_size, list_used;
    int pending;
    bool listed;
} me;

static void put(int at, int64_t v) { atomic_store(&me.shared[at], v); }
static int64_t get(int at) { return atomic_load(&me.shared[at]); }

static void ring_the_bell(void) {
    atomic_fetch_add(&me.shared[BELL_AT], 1);
    syscall(SYS_futex, (uint32_t *)(void *)&me.shared[BELL_AT], FUTEX_WAKE, 1, NULL, NULL, 0);
}
static void tell_state(int64_t state) {
    put(STATE_AT, state);
    ring_the_bell();
}

/* --- Sound: runs on PipeWire's own thread, and must not wait for anything */
/* The mixer's samples have 30 fractional bits, and room for twice as much as can be heard */
static int32_t twice(uint32_t half) {
    int64_t v = 2 * (int64_t)(int32_t)half;
    return v > INT32_MAX ? INT32_MAX : v < INT32_MIN ? INT32_MIN : (int32_t)v;
}
static void on_process(void *data) {
    (void)data;
    struct pw_buffer *b = pw_stream_dequeue_buffer(me.stream);
    if (!b) return;
    struct spa_data *d = &b->buffer->datas[0];
    if (!d->data) {
        pw_stream_queue_buffer(me.stream, b);
        return;
    }
    uint32_t n = d->maxsize / 8;
    if (b->requested && b->requested < n) n = (uint32_t)b->requested;
    int64_t written = get(WRITTEN_AT), from = get(READ_AT), there = written - from;
    /* The program may be gone mad: then there is nothing */
    if (there < 0 || there > me.frames || from < 0) there = 0;
    uint32_t some = there < (int64_t)n ? (uint32_t)there : n;
    int32_t *out = d->data;
    for (uint32_t i = 0; i < some; i++) {
        uint64_t both = (uint64_t)atomic_load_explicit(&me.shared[RING_AT + ((from + i) & (me.frames - 1))], memory_order_relaxed);
        out[2 * i] = twice((uint32_t)both);
        out[2 * i + 1] = twice((uint32_t)(both >> 32));
    }
    memset(out + 2 * (size_t)some, 0, 8 * (size_t)(n - some));
    d->chunk->offset = 0;
    d->chunk->stride = 8;
    d->chunk->size = n * 8;
    b->size = n;
    pw_stream_queue_buffer(me.stream, b);
    put(READ_AT, from + some);
    if (some) me.begun = true;
    if (me.begun && some < n) atomic_fetch_add(&me.shared[GAPS_AT], 1);

    struct pw_time t;
    if (pw_stream_get_time_n(me.stream, &t, sizeof t) == 0 && t.rate.denom) {
        /* what the graph and the card have, and what is still in this stream */
        int64_t late = t.delay * me.rate * t.rate.num / t.rate.denom + (int64_t)t.queued + (int64_t)t.buffered;
        int64_t s = get(CLOCK_AT) | 1;
        put(CLOCK_AT, s);
        put(CLOCK_AT + 1, t.now);
        put(CLOCK_AT + 2, from + some);
        put(CLOCK_AT + 3, late);
        put(CLOCK_AT + 4, me.rate);
        put(CLOCK_AT + 5, n);
        put(CLOCK_AT, s + 1);
    }
    ring_the_bell();
}

static void on_state(void *data, enum pw_stream_state old, enum pw_stream_state state, const char *error) {
    (void)data;
    (void)old;
    switch (state) {
    case PW_STREAM_STATE_ERROR:
        fprintf(stderr, "npkpw: the stream failed: %s\n", error ? error : "no reason");
        tell_state(FAILED);
        break;
    case PW_STREAM_STATE_UNCONNECTED:
        tell_state(FAILED);
        break;
    case PW_STREAM_STATE_CONNECTING: tell_state(CONNECTING); break;
    case PW_STREAM_STATE_PAUSED: tell_state(PAUSED); break;
    case PW_STREAM_STATE_STREAMING: tell_state(PLAYING); break;
    }
}
static const struct pw_stream_events STREAM_EVENTS = {
    PW_VERSION_STREAM_EVENTS, .state_changed = on_state, .process = on_process,
};

static void on_core_error(void *data, uint32_t id, int seq, int res, const char *message) {
    (void)data;
    (void)seq;
    fprintf(stderr, "npkpw: PipeWire says: %s (%s)\n", message, spa_strerror(res));
    if (id == PW_ID_CORE && me.shared) tell_state(FAILED);
    pw_thread_loop_signal(me.loop, false);
}
static void on_core_done(void *data, uint32_t id, int seq) {
    (void)data;
    if (id == PW_ID_CORE && seq == me.pending) {
        me.listed = true;
        pw_thread_loop_signal(me.loop, false);
    }
}
static const struct pw_core_events CORE_EVENTS = {PW_VERSION_CORE_EVENTS, .done = on_core_done, .error = on_core_error};

/* --- What a helper for sound never needs to do is forbidden, so that a mistake in a library does less harm */
static void forbid(void) {
    static const int NEVER[] = {
        SYS_execve, SYS_execveat, SYS_ptrace, SYS_process_vm_readv, SYS_process_vm_writev, SYS_mount, SYS_umount2, SYS_pivot_root,
        SYS_bpf, SYS_kexec_load, SYS_init_module, SYS_finit_module, SYS_delete_module, SYS_setuid, SYS_setgid, SYS_unlink,
        SYS_unlinkat, SYS_rename, SYS_renameat2, SYS_chroot, SYS_keyctl, SYS_add_key, SYS_userfaultfd, SYS_perf_event_open,
    };
    enum { COUNT = sizeof NEVER / sizeof *NEVER };
    struct sock_filter f[COUNT + 10];
    int n = 0;
    f[n++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch));
    f[n++] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0);
    f[n++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS);
    f[n++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr));
    for (int i = 0; i < COUNT; i++)
        f[n++] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, (uint32_t)NEVER[i], (uint8_t)(COUNT - i + 3), 0);
    /* sockets only to other programs of this machine */
    f[n++] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, SYS_socket, 0, 2);
    f[n++] = (struct sock_filter)BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0]));
    f[n++] = (struct sock_filter)BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, 1 /* AF_UNIX */, 0, 1);
    f[n++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW);
    f[n++] = (struct sock_filter)BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM);
    struct sock_fprog p = {(unsigned short)n, f};
    if (prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) || prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &p))
        fprintf(stderr, "npkpw: this kernel has no seccomp; going on without\n");
}

/* --- Requests */
static bool connect_core(void) {
    if (me.core) return true;
    pw_init(NULL, NULL);
    me.loop = pw_thread_loop_new("npkaudio", NULL);
    if (!me.loop) return false;
    me.context = pw_context_new(pw_thread_loop_get_loop(me.loop), NULL, 0);
    if (!me.context || pw_thread_loop_start(me.loop)) return false;
    pw_thread_loop_lock(me.loop);
    me.core = pw_context_connect(me.context, NULL, 0);
    if (me.core) pw_core_add_listener(me.core, &me.core_listener, &CORE_EVENTS, NULL);
    pw_thread_loop_unlock(me.loop);
    if (!me.core) fprintf(stderr, "npkpw: no PipeWire: %s\n", strerror(errno));
    return me.core != NULL;
}

static int64_t open_stream(const char *name, const char *target, int64_t at) {
    if (me.stream) return -2;
    if (at < 0 || at % 64 || (uint64_t)at > me.bridge.bulk_size || me.bridge.bulk_size - (uint64_t)at < 8 * RING_AT) return -2;
    _Atomic int64_t *shared = (_Atomic int64_t *)(void *)(me.bridge.shm + me.bridge.bulk_offset + at);
    if ((uintptr_t)shared % 8 || atomic_load(&shared[MAGIC_AT]) != MAGIC) return -2;
    me.frames = atomic_load(&shared[FRAMES_AT]);
    me.rate = atomic_load(&shared[RATE_AT]);
    if (me.frames < 256 || me.frames > 1 << 20 || me.frames & (me.frames - 1) || me.rate < 8000 || me.rate > 384000 ||
        (me.bridge.bulk_size - (uint64_t)at) / 8 - RING_AT < (uint64_t)me.frames)
        return -2;
    if (!connect_core()) return -1;
    me.shared = shared;
    char latency[48];
    snprintf(latency, sizeof latency, "%d/%lld", 256, (long long)me.rate);
    struct pw_properties *p = pw_properties_new(PW_KEY_MEDIA_TYPE, "Audio", PW_KEY_MEDIA_CATEGORY, "Playback", PW_KEY_APP_NAME,
                                                name, PW_KEY_NODE_NAME, name, PW_KEY_NODE_LATENCY, latency, NULL);
    if (*target) pw_properties_set(p, PW_KEY_TARGET_OBJECT, target);
    uint8_t room[512];
    struct spa_pod_builder builder = SPA_POD_BUILDER_INIT(room, sizeof room);
    struct spa_audio_info_raw info = {.format = SPA_AUDIO_FORMAT_S32_LE, .rate = (uint32_t)me.rate, .channels = 2,
                                      .position = {SPA_AUDIO_CHANNEL_FL, SPA_AUDIO_CHANNEL_FR}};
    const struct spa_pod *params[] = {spa_format_audio_raw_build(&builder, SPA_PARAM_EnumFormat, &info)};
    int r = -1;
    put(STATE_AT, CONNECTING);
    pw_thread_loop_lock(me.loop);
    me.stream = pw_stream_new(me.core, name, p);
    if (me.stream) {
        pw_stream_add_listener(me.stream, &me.stream_listener, &STREAM_EVENTS, NULL);
        r = pw_stream_connect(me.stream, PW_DIRECTION_OUTPUT, PW_ID_ANY,
                              PW_STREAM_FLAG_AUTOCONNECT | PW_STREAM_FLAG_MAP_BUFFERS | PW_STREAM_FLAG_RT_PROCESS, params, 1);
    }
    pw_thread_loop_unlock(me.loop);
    return r < 0 ? -1 : 0;
}

/* While there is nothing to play, PipeWire needn't ask for it, and may switch the card off */
static int64_t set_active(bool on) {
    if (!me.stream) return -1;
    pw_thread_loop_lock(me.loop);
    int r = pw_stream_set_active(me.stream, on);
    pw_thread_loop_unlock(me.loop);
    me.begun = false;
    return r < 0 ? -1 : 0;
}

/* One line for each loudspeaker: its name for `target`, a tab, and what people call it */
static void add_text(const char *s, char end) {
    for (; *s && me.list_used + 1 < me.list_size; s++) me.list[me.list_used++] = (unsigned char)*s < 32 ? ' ' : *s;
    if (me.list_used + 1 < me.list_size) me.list[me.list_used++] = end;
}
static void on_global(void *data, uint32_t id, uint32_t permissions, const char *type, uint32_t version, const struct spa_dict *props) {
    (void)data, (void)id, (void)permissions, (void)version;
    if (!props || strcmp(type, PW_TYPE_INTERFACE_Node)) return;
    const char *kind = spa_dict_lookup(props, PW_KEY_MEDIA_CLASS), *name = spa_dict_lookup(props, PW_KEY_NODE_NAME);
    const char *says = spa_dict_lookup(props, PW_KEY_NODE_DESCRIPTION);
    if (!kind || !name || strncmp(kind, "Audio/Sink", 10)) return;
    add_text(name, '\t');
    add_text(says ? says : name, '\n');
}
static const struct pw_registry_events REGISTRY_EVENTS = {PW_VERSION_REGISTRY_EVENTS, .global = on_global};
static int64_t list_sinks(int64_t at, int64_t size) {
    if (!me.core) return -1;
    if (at < 0 || size < 1 || (uint64_t)at > me.bridge.bulk_size || (uint64_t)size > me.bridge.bulk_size - (uint64_t)at) return -2;
    me.list = (char *)me.bridge.shm + me.bridge.bulk_offset + at;
    me.list_size = (size_t)size;
    me.list_used = 0;
    me.listed = false;
    pw_thread_loop_lock(me.loop);
    me.registry = pw_core_get_registry(me.core, PW_VERSION_REGISTRY, 0);
    if (me.registry) {
        pw_registry_add_listener(me.registry, &me.registry_listener, &REGISTRY_EVENTS, NULL);
        me.pending = pw_core_sync(me.core, PW_ID_CORE, 0);
        struct timespec until;
        pw_thread_loop_get_time(me.loop, &until, 2 * SPA_NSEC_PER_SEC);
        while (!me.listed && pw_thread_loop_timed_wait_full(me.loop, &until) == 0) { }
        spa_hook_remove(&me.registry_listener);
        pw_proxy_destroy((struct pw_proxy *)me.registry);
    }
    pw_thread_loop_unlock(me.loop);
    return (int64_t)me.list_used;
}

/* Bytes out of the arguments; no more than `most` */
static const uint8_t *bytes_of(const npkdrv_desc *r, const int64_t *slot, uint64_t most, uint64_t *n) {
    uint64_t from = (uint64_t)slot[0], begins = r->arg_off - me.bridge.bulk_offset;
    *n = (uint64_t)slot[1];
    if (from < begins || from - begins > r->arg_len || *n > r->arg_len - (from - begins) || *n > most) return NULL;
    return me.bridge.shm + me.bridge.bulk_offset + from;
}
/* NAME=value and a 0, one behind the other: only what PipeWire's library has a use for */
static bool take_environment(const npkdrv_desc *r, const int64_t *slot) {
    static const char *const KNOWN[] = {
        "XDG_RUNTIME_DIR", "PIPEWIRE_RUNTIME_DIR", "PIPEWIRE_REMOTE", "PIPEWIRE_NODE", "PIPEWIRE_LATENCY", "PIPEWIRE_CONFIG_DIR",
        "PIPEWIRE_CONFIG_NAME", "PIPEWIRE_DEBUG", "HOME", "XDG_CONFIG_HOME", "DBUS_SYSTEM_BUS_ADDRESS",
    };
    uint64_t n;
    const uint8_t *b = bytes_of(r, slot, 8192, &n);
    if (!b) return false;
    char *all = malloc(n + 1);
    if (!all) return false;
    memcpy(all, b, n);
    all[n] = 0;
    for (char *one = all; one < all + n; one += strlen(one) + 1) {
        char *value = strchr(one, '=');
        if (!value) continue;
        *value++ = 0;
        for (size_t i = 0; i < sizeof KNOWN / sizeof *KNOWN; i++)
            if (!strcmp(one, KNOWN[i])) setenv(one, value, 1);
        one = value;
    }
    free(all);
    return true;
}
/* A text: bytes that can be printed, and a 0 behind them */
static bool text(const npkdrv_desc *r, const int64_t *slot, char *out, size_t size) {
    uint64_t n;
    const uint8_t *b = bytes_of(r, slot, size - 1, &n);
    if (!b) return false;
    for (uint64_t i = 0; i < n; i++) out[i] = b[i] < 32 || b[i] == 127 ? '?' : (char)b[i];
    out[n] = 0;
    return true;
}
static bool handle(const npkdrv_desc *r, int64_t *result) {
    npkdrv *d = &me.bridge;
    if (r->arg_off < d->bulk_offset || r->arg_off % 8 || r->arg_off - d->bulk_offset > d->bulk_size ||
        r->arg_len > d->bulk_size - (r->arg_off - d->bulk_offset))
        return false;
    int64_t a[7];
    size_t slots = r->kernel_id == 0 ? 7 : r->kernel_id == 1 ? 1 : r->kernel_id == 2 ? 2 : 0;
    if (!slots || r->arg_len < 8 * slots) return false;
    memcpy(a, d->shm + r->arg_off, 8 * slots);
    if (r->kernel_id == 1) {
        *result = set_active(a[0] != 0);
        return true;
    }
    if (r->kernel_id == 2) {
        *result = list_sinks(a[0], a[1]);
        return true;
    }
    char name[256], target[512];
    if (!take_environment(r, a) || !text(r, a + 2, name, sizeof name) || !text(r, a + 4, target, sizeof target)) return false;
    *result = open_stream(name, target, a[6]);
    if (!*result) forbid();
    return true;
}

int main(void) {
    npkdrv *d = &me.bridge;
    if (npkdrv_init(d, npkdrv_iface_hash(INTERFACE))) return 2;
    if (d->bulk_offset > d->shm_size || d->bulk_size > d->shm_size - d->bulk_offset || d->bulk_offset % 8) return 2;
    npkdrv_desc r;
    int state;
    while ((state = npkdrv_next(d, &r)) == 1) {
        int64_t result = 0;
        bool good = handle(&r, &result);
        if (good) {
            if (r.resp_off > d->shm_size - 8 || r.resp_off % 8) return 3;
            memcpy(d->shm + r.resp_off, &result, 8);
        }
        if (npkdrv_complete(r.seq, good ? 0 : 1)) break;
    }
    if (me.loop) {
        pw_thread_loop_lock(me.loop);
        if (me.stream) pw_stream_destroy(me.stream);
        if (me.core) pw_core_disconnect(me.core);
        pw_thread_loop_unlock(me.loop);
        pw_thread_loop_stop(me.loop);
        if (me.context) pw_context_destroy(me.context);
        pw_thread_loop_destroy(me.loop);
        pw_deinit();
    }
    return state == 0 ? 0 : 3;
}
