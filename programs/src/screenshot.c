/* screenshot: saves what the display shows as a picture on the USB drive. On the unit it only reads
   memory: it draws nothing, sends nothing, and does not use the unit's screen library.

   Several programs draw at the same time, each into its own framebuffers. The display controller
   lays up to four of them over each other. /bin/screen decides which, so this program reads the
   records of /bin/screen, copies the framebuffers that are on the display, and lays them over each
   other in the same way.

   Usage: screenshot <report file> <picture file without ending> [<delay in seconds> [all]]

     <picture>.bmp        the picture, 800x480
     <picture>_1.bmp ...  the single framebuffers, when the report says "NOT SURE" or with "all".
                          One that this program cannot draw is saved as it is, ending in .raw
     <picture>_b0000000.bmp ...  the framebuffers with a fixed address, when the records of
                          /bin/screen cannot be used or with "all"

   Exit 0 means that <picture>.bmp is saved. */
#include "unit.h"
#include "md5.h"

/* seconds for everything but the delay */
#define TIME_LIMIT 60
#define LONGEST_DELAY 600
#define MAX_ATTEMPTS 20
#define LARGEST_RAW (4 << 20)

#define WIDTH 800
#define HEIGHT 480
#define PIXELS (WIDTH * HEIGHT)

/* readdir: where an entry has its name */
#define ENTRY_NAME 20

/* /bin/screen of firmware 0141. It always runs at the address it was linked for. The offsets below
   are only right for exactly this file, so its code is compared first. */
#define SERVER_CODE 0x100000
#define SERVER_CODE_SIZE 0x59ff0
#define ELF_CODE_SIZE 0x84 /* where the file header says it */
#define SERVER_END 0x80000000u /* programs have no memory from here on */
#define SERVER_MD5 "020e0ae634fa3c3d7dac3f3573d854d8"

/* its list of displays */
#define DISPLAY_COUNT 0x15c540
#define DISPLAY_LIST 0x15c544

/* A display */
#define DISPLAY_SIZE 0xb30
#define DISPLAY_UPDATES 0x1c
#define DISPLAY_ATTACHED 0x38
#define DISPLAY_WIDTH 0x44
#define DISPLAY_HEIGHT 0x48
#define DISPLAY_BACKGROUND 0x6c
#define DISPLAY_MIXED_WINDOW 0x108 /* shows the framebuffer that the windows below are mixed into */
#define DISPLAY_MIXED_LIST 0x15c
#define DISPLAY_ONLY_WINDOW 0x174
#define DISPLAY_SHOWS_ONLY 0x180 /* the only window is shown directly, nothing is mixed */
#define DISPLAY_PIPELINE_COUNT 0x7f0
#define DISPLAY_PIPELINES 0x7f4

/* A pipeline: the display controller shows one framebuffer through it */
#define PIPELINE_SIZE 0x2c
#define PIPELINE_ORDER 8 /* the highest number is in front */
#define PIPELINE_WINDOW 0x24

/* A window. The values from the pipeline on are there twice: as they are set, and COMMITTED bytes
   before that as they were when the windows were mixed. */
#define WINDOW_SIZE 0x440
#define WINDOW_COMMITTED_NEXT 0xd4
#define WINDOW_STREAM 0x13c
#define WINDOW_SHOWN 0x144 /* x, y in 1/256 pixels */
#define WINDOW_SHOWN_SIZE 0x154
#define WINDOW_SOURCE 0x164
#define WINDOW_SOURCE_SIZE 0x174
#define WINDOW_TURNED 0x194     /* degrees (u16), way of mixing (u8) */
#define WINDOW_ALPHA 0x198      /* alpha of the whole window, flipped, mirrored (u8 each) */
#define WINDOW_TRANSPARENCY 0x2a0
#define WINDOW_POSTS 0x438
#define COMMITTED 0x64

/* Ways of mixing. The unit's windows all use BY_ALPHA. */
enum { OPAQUE = 0, BY_ALPHA = 3, WITHOUT_ALPHA = 4 };

/* A stream: the framebuffers of a window */
#define STREAM_SIZE 0x18
#define STREAM_COUNT 0 /* s8 */
#define STREAM_FRONT 1 /* s8, the one on the display */
#define STREAM_BUFFERS 0x10
#define STREAM_BUFFER_SIZE 0x88 /* starts with the address of the image */

/* An image: one framebuffer */
#define IMAGE_SIZE 0x58
#define IMAGE_WIDTH 0
#define IMAGE_HEIGHT 4
#define IMAGE_FORMAT 8
#define IMAGE_ADDRESS 0x28 /* physical, 64 bits */
#define IMAGE_STRIDE 0x30

/* The pixel formats that the unit's windows use: 4 bytes, the last one is alpha or nothing */
enum { RGBA8888 = 8, RGBX8888 };

#define WORD(record, offset) ((record)[(offset) / 4])
#define BYTE(record, offset) (((const u8 *)(record))[offset])

/* The memory chips. Nothing else may be read: reading some devices changes them. */
#define MEMORY_START 0x80000000u
#define MEMORY_END 0xc0000000u

/* Framebuffers with a fixed address, from a table in the unit's libacua_graphics.so. All are
   800x480 with 4 bytes per pixel. */
static const u32 fixed_framebuffers[] = {
    0xb0000000, 0xb0180000, /* menus */
    0xb0ec0000, 0xb1040000, /* apps */
    0xb11c0000, 0xb1340000, /* signs on the map */
    0xb14c0000, 0xb1640000, /* map */
    0xb0300000,             /* in front of the menus */
};

#define MAX_LAYERS 4 /* on pipelines, and as many again that are mixed into one of those */

typedef struct {
    u32 order; /* the highest number is in front */
    u32 window, front, posts;
    u32 address, width, height, stride, format;
    int x, y, shown_width, shown_height;
    int source_x, source_y, source_width, source_height;
    u32 transparency, alpha, turned;
} layer_t;

/* Everything that decides what the display shows */
typedef struct {
    u32 updates, background;
    u32 shown_count, mixed_count;
    layer_t shown[MAX_LAYERS]; /* from back to front */
    layer_t mixed[MAX_LAYERS]; /* windows that are mixed into one of them, from back to front */
} scene_t;

static FILE *report;
static const char *picture_name;
static char path[256];
static int server = -1;
static scene_t scene, scene_after;
static u32 doubts;
static u32 half_transparent, compared, different; /* pixels */

/* 32 bits per pixel: alpha, red, green, blue */
static u32 *pictures;
#define SHOWN_PIXELS(i) (pictures + (i) * PIXELS)
#define MIXED_PIXELS(i) (pictures + (MAX_LAYERS + (i)) * PIXELS)
#define RESULT_PIXELS (pictures + 2 * MAX_LAYERS * PIXELS)
#define CHECK_PIXELS (pictures + (2 * MAX_LAYERS + 1) * PIXELS)
#define PICTURES_SIZE ((2 * MAX_LAYERS + 2) * PIXELS * 4)

static void on_fault(int signal_number) {
    (void)signal_number;
    _exit(90);
}

/* the time limit is over */
static void on_alarm(int signal_number) {
    (void)signal_number;
    _exit(91);
}

static int same(const void *a, const void *b, u32 size) {
    const u8 *x = a, *y = b;
    while (size--)
        if (*x++ != *y++)
            return 0;
    return 1;
}

/* When the drive was pulled: stop without another word. */
static void save_report(void) {
    if (fflush(report) || ferror(report))
        _exit(5);
}

static int finish(int code, const char *result) {
    fprintf(report, "RESULT: %s (%d)\nEND\n", result, code);
    save_report();
    if (fsync(fileno(report)) || fclose(report))
        return 5;
    printf("%s (%d)\n", result, code);
    return code;
}

static void doubt(const char *reason) {
    fprintf(report, "NOT SURE: %s\n", reason);
    doubts++;
}

/* Reads memory of a program that runs. An address that is not there is only an error. */
static int read_process(int process, u32 address, void *data, u32 size) {
    u8 *p = data;
    int n;
    if (lseek64(process, address, SEEK_SET) != address)
        return 0;
    while (size) {
        n = read(process, p, size);
        if (n <= 0)
            return 0;
        p += n;
        size -= n;
    }
    return 1;
}

static int read_server(u32 address, void *data, u32 size) {
    if (address < SERVER_CODE || address >= SERVER_END || address & 3)
        return 0;
    return read_process(server, address, data, size);
}

static u32 read_server_word(u32 address) {
    u32 word;
    return read_server(address, &word, 4) ? word : 0;
}

static int is_server(int process) {
    static u32 code[4096];
    u32 at, size, i;
    u8 digest[16];
    char text[33];
    md5_t md5;
    md5_init(&md5);
    for (at = 0; at < SERVER_CODE_SIZE; at += size) {
        size = SERVER_CODE_SIZE - at < sizeof code ? SERVER_CODE_SIZE - at : sizeof code;
        if (!read_process(process, SERVER_CODE + at, code, size))
            return 0;
        /* most programs start at the same address, but already their size is different */
        if (!at && WORD(code, ELF_CODE_SIZE) != SERVER_CODE_SIZE)
            return 0;
        md5_add(&md5, (u8 *)code, size);
    }
    md5_end(&md5, digest);
    for (i = 0; i < sizeof digest; i++)
        sprintf(text + 2 * i, "%02x", digest[i]);
    return !strcmp(text, SERVER_MD5);
}

/* Finds /bin/screen among all programs by its code. */
static int find_server(void) {
    char name[32];
    const char *digits;
    u8 *entry;
    u32 process;
    void *list = opendir("/proc");
    if (!list)
        return 0;
    while (server < 0 && (entry = readdir(list))) {
        process = 0;
        for (digits = (const char *)entry + ENTRY_NAME; *digits >= '0' && *digits <= '9'; digits++)
            process = process * 10 + (*digits - '0');
        /* 1 is the kernel */
        if (*digits || process < 2)
            continue;
        sprintf(name, "/proc/%u/as", process);
        server = open(name, O_RDONLY);
        if (server < 0)
            continue;
        if (is_server(server)) {
            fprintf(report, "/bin/screen is process %u\n", process);
        } else {
            close(server);
            server = -1;
        }
    }
    closedir(list);
    return server >= 0;
}

/* Reads what a window shows. Returns 0 if the records make no sense. *is_empty: shows nothing. */
static int read_layer(u32 address, u32 committed, layer_t *layer, int *is_empty) {
    static u32 window[WINDOW_SIZE / 4], stream[STREAM_SIZE / 4], image[IMAGE_SIZE / 4];
    u32 buffer;
    int count, front;
    *is_empty = 0;
    if (!read_server(address, window, sizeof window) ||
        !read_server(WORD(window, WINDOW_STREAM - committed), stream, sizeof stream))
        return 0;
    count = (signed char)BYTE(stream, STREAM_COUNT);
    front = (signed char)BYTE(stream, STREAM_FRONT);
    if (count < 0 || count > 16 || front < -1 || front >= count)
        return 0;
    if (front < 0) {
        *is_empty = 1;
        return 1;
    }
    buffer = WORD(stream, STREAM_BUFFERS) + front * STREAM_BUFFER_SIZE;
    if (!read_server(read_server_word(buffer), image, sizeof image))
        return 0;

    layer->window = address;
    layer->front = front;
    layer->posts = WORD(window, WINDOW_POSTS);
    layer->address = WORD(image, IMAGE_ADDRESS);
    layer->width = WORD(image, IMAGE_WIDTH);
    layer->height = WORD(image, IMAGE_HEIGHT);
    layer->stride = WORD(image, IMAGE_STRIDE);
    layer->format = WORD(image, IMAGE_FORMAT);
    layer->x = (int)WORD(window, WINDOW_SHOWN - committed) >> 8;
    layer->y = (int)WORD(window, WINDOW_SHOWN + 4 - committed) >> 8;
    layer->shown_width = (int)WORD(window, WINDOW_SHOWN_SIZE - committed) >> 8;
    layer->shown_height = (int)WORD(window, WINDOW_SHOWN_SIZE + 4 - committed) >> 8;
    layer->source_x = (int)WORD(window, WINDOW_SOURCE - committed) >> 8;
    layer->source_y = (int)WORD(window, WINDOW_SOURCE + 4 - committed) >> 8;
    layer->source_width = (int)WORD(window, WINDOW_SOURCE_SIZE - committed) >> 8;
    layer->source_height = (int)WORD(window, WINDOW_SOURCE_SIZE + 4 - committed) >> 8;
    layer->alpha = BYTE(window, WINDOW_ALPHA - committed);
    layer->turned = (WORD(window, WINDOW_TURNED - committed) & 0xffff) |
                    BYTE(window, WINDOW_ALPHA + 1 - committed) |
                    BYTE(window, WINDOW_ALPHA + 2 - committed);
    layer->transparency = committed ? BYTE(window, WINDOW_TURNED + 2 - committed)
                                    : WORD(window, WINDOW_TRANSPARENCY);

    /* Nothing below here may be able to read outside the framebuffer. */
    return !WORD(image, IMAGE_ADDRESS + 4) && !(layer->address & 3) && !(layer->stride & 3) &&
           layer->width - 1 < 4096 && layer->height - 1 < 4096 && layer->stride >= layer->width &&
           layer->stride <= 4 * 4096 && layer->address >= MEMORY_START &&
           layer->address <= MEMORY_END - layer->stride * layer->height && layer->source_x >= 0 &&
           layer->source_y >= 0 && layer->source_width > 0 && layer->source_height > 0 &&
           layer->source_width <= (int)layer->width - layer->source_x &&
           layer->source_height <= (int)layer->height - layer->source_y && layer->x > -4096 &&
           layer->x < 4096 && layer->y > -4096 && layer->y < 4096 && layer->shown_width > 0 &&
           layer->shown_width < 4096 && layer->shown_height > 0 && layer->shown_height < 4096;
}

/* Reads everything that decides what the display shows. Returns 0, or what makes no sense. */
static const char *read_scene(scene_t *now) {
    static u32 display[DISPLAY_SIZE / 4], pipeline[PIPELINE_SIZE / 4];
    u32 i, k, count = read_server_word(DISPLAY_COUNT), list = read_server_word(DISPLAY_LIST);
    u32 window, next;
    layer_t layer;
    int is_empty;
    memset(now, 0, sizeof *now);
    memset(display, 0, sizeof display);
    if (!count || count > 8)
        return "no list of displays";
    for (i = 0; i < count; i++) {
        if (!read_server(list + i * DISPLAY_SIZE, display, sizeof display))
            return "a display is not readable";
        if (WORD(display, DISPLAY_ATTACHED) && WORD(display, DISPLAY_WIDTH) == WIDTH &&
            WORD(display, DISPLAY_HEIGHT) == HEIGHT)
            break;
    }
    if (i == count)
        return "no display with 800x480";
    now->updates = WORD(display, DISPLAY_UPDATES);
    now->background = WORD(display, DISPLAY_BACKGROUND);

    count = WORD(display, DISPLAY_PIPELINE_COUNT);
    if (count > MAX_LAYERS)
        return "too many pipelines";
    for (i = 0; i < count; i++) {
        if (!read_server(WORD(display, DISPLAY_PIPELINES) + i * PIPELINE_SIZE, pipeline,
                         sizeof pipeline))
            return "a pipeline is not readable";
        window = WORD(pipeline, PIPELINE_WINDOW);
        if (!window)
            continue;
        if (window == WORD(display, DISPLAY_MIXED_WINDOW)) {
            if (WORD(display, DISPLAY_SHOWS_ONLY) && WORD(display, DISPLAY_ONLY_WINDOW)) {
                window = WORD(display, DISPLAY_ONLY_WINDOW);
            } else {
                for (next = WORD(display, DISPLAY_MIXED_LIST); next;
                     next = read_server_word(next + WINDOW_COMMITTED_NEXT)) {
                    if (now->mixed_count == MAX_LAYERS)
                        return "too many windows in one framebuffer";
                    if (!read_layer(next, COMMITTED, &now->mixed[now->mixed_count], &is_empty))
                        return "a mixed window makes no sense";
                    now->mixed_count += !is_empty;
                }
            }
        }
        memset(&layer, 0, sizeof layer);
        layer.order = WORD(pipeline, PIPELINE_ORDER);
        if (!read_layer(window, 0, &layer, &is_empty))
            return "a window makes no sense";
        if (is_empty)
            continue;
        for (k = now->shown_count++; k && now->shown[k - 1].order > layer.order; k--)
            memcpy(&now->shown[k], &now->shown[k - 1], sizeof layer);
        memcpy(&now->shown[k], &layer, sizeof layer);
    }
    return now->shown_count ? 0 : "nothing is shown";
}

static int is_drawable(const layer_t *layer) {
    return (layer->format == RGBA8888 || layer->format == RGBX8888) &&
           layer->stride >= 4 * layer->width &&
           layer->source_width * layer->source_height <= PIXELS;
}

static int is_mixed_simply(const layer_t *layer) {
    return layer->transparency == OPAQUE || layer->transparency == BY_ALPHA ||
           layer->transparency == WITHOUT_ALPHA;
}

/* Copies the visible part of a framebuffer. The memory is mapped uncached, like the display
   controller sees it. */
static int copy_pixels(const layer_t *layer, u32 *pixels) {
    u32 always_visible = layer->format == RGBX8888 ? 0xff000000 : 0;
    u32 first = layer->address + layer->source_y * layer->stride + layer->source_x * 4;
    u32 start = first & ~0xfffu;
    u32 size = first - start + layer->source_height * layer->stride;
    const u8 *memory = mmap_device_memory(0, size, PROT_READ | PROT_NOCACHE, 0, start);
    const u8 *row = memory + (first - start);
    int x, y;
    if (memory == MAP_FAILED)
        return 0;
    for (y = 0; y < layer->source_height; y++, row += layer->stride)
        for (x = 0; x < layer->source_width; x++)
            *pixels++ = R32(row + 4 * x) | always_visible;
    munmap((void *)memory, size);
    return 1;
}

/* Lays a layer over a picture as the display controller does. It takes the colours as not yet
   multiplied by alpha. Returns the number of half transparent pixels.
   only_solid: does not mix. A half transparent pixel makes the pixel below unknown, which is 0. */
static u32 lay_over(u32 *picture, const layer_t *layer, const u32 *pixels, int only_solid) {
    u32 count = 0, front, back, alpha, result;
    int x, y, shift;
    for (y = 0; y < layer->shown_height; y++) {
        const u32 *row =
            pixels + (y * layer->source_height / layer->shown_height) * layer->source_width;
        if (layer->y + y < 0 || layer->y + y >= HEIGHT)
            continue;
        for (x = 0; x < layer->shown_width; x++) {
            u32 *target = picture + (layer->y + y) * WIDTH + layer->x + x;
            if (layer->x + x < 0 || layer->x + x >= WIDTH)
                continue;
            front = row[x * layer->source_width / layer->shown_width];
            alpha = (layer->transparency == BY_ALPHA ? front >> 24 : 255) * layer->alpha / 255;
            if (alpha == 255)
                *target = front | 0xff000000;
            if (alpha == 0 || alpha == 255)
                continue;
            count++;
            if (only_solid) {
                *target = 0;
                continue;
            }
            back = *target;
            result = 0xff000000;
            for (shift = 0; shift < 24; shift += 8)
                result |= ((front >> shift & 255) * alpha + (back >> shift & 255) * (255 - alpha) +
                           127) / 255 << shift;
            *target = result;
        }
    }
    return count;
}

/* Lays the layers over each other in RESULT_PIXELS. */
static void make_picture(void) {
    u32 i;
    for (i = 0; i < PIXELS; i++)
        RESULT_PIXELS[i] = scene.background | 0xff000000;
    half_transparent = 0;
    for (i = 0; i < scene.shown_count; i++)
        if (is_drawable(&scene.shown[i]))
            half_transparent += lay_over(RESULT_PIXELS, &scene.shown[i], SHOWN_PIXELS(i), 0);
}

static int is_similar(u32 a, u32 b) {
    int shift, difference;
    for (shift = 0; shift < 24; shift += 8) {
        difference = (int)(a >> shift & 255) - (int)(b >> shift & 255);
        if (difference < -8 || difference > 8)
            return 0;
    }
    return 1;
}

/* The unit has mixed some windows into the front layer. Doing the same again shows whether that
   layer was read from the right place, and whether it already has the newest pictures. */
static int is_front_layer_right(void) {
    u32 i;
    memset(CHECK_PIXELS, 0, PIXELS * 4);
    compared = different = 0;
    for (i = 0; i < scene.mixed_count; i++) {
        if (!is_drawable(&scene.mixed[i]) || !is_mixed_simply(&scene.mixed[i]) ||
            scene.mixed[i].turned)
            return 1;
        lay_over(CHECK_PIXELS, &scene.mixed[i], MIXED_PIXELS(i), 1);
    }
    for (i = 0; i < PIXELS; i++) {
        if (CHECK_PIXELS[i]) {
            compared++;
            different += !is_similar(CHECK_PIXELS[i], RESULT_PIXELS[i]);
        }
    }
    return different <= PIXELS / 100;
}

/* Copies all layers and makes the picture. Tries again when a program finished a new picture in the
   meantime: then parts of the old and the new one could be in the same copy. */
static const char *capture(void) {
    const char *error;
    u32 attempt, i;
    int copied, is_steady;
    for (attempt = 1;; attempt++) {
        error = read_scene(&scene);
        copied = 1;
        for (i = 0; !error && i < scene.shown_count; i++)
            if (is_drawable(&scene.shown[i]))
                copied &= copy_pixels(&scene.shown[i], SHOWN_PIXELS(i));
        for (i = 0; !error && i < scene.mixed_count; i++)
            if (is_drawable(&scene.mixed[i]))
                copied &= copy_pixels(&scene.mixed[i], MIXED_PIXELS(i));
        if (!copied)
            return "a framebuffer cannot be mapped";
        if (!error)
            error = read_scene(&scene_after);
        is_steady = same(&scene, &scene_after, sizeof scene);
        if (!error) {
            make_picture();
            if ((is_front_layer_right() && is_steady) || attempt == MAX_ATTEMPTS) {
                fprintf(report, "copied, attempt %u\n", attempt);
                if (!is_steady)
                    doubt("the display changed during every attempt");
                else if (different > PIXELS / 100)
                    doubt("the front layer is not what its windows show");
                return 0;
            }
        } else if (attempt == MAX_ATTEMPTS) {
            return error;
        }
        delay(attempt * 5);
    }
}

static void describe(const char *kind, u32 number, const layer_t *layer) {
    fprintf(report,
            "%s %u: address %x, %ux%u, %u bytes per row, format %u, part %d,%d %dx%d shown at "
            "%d,%d %dx%d, transparency %u, alpha %u, turned %x, buffer %u, %u pictures so far\n",
            kind, number, layer->address, layer->width, layer->height, layer->stride,
            layer->format, layer->source_x, layer->source_y, layer->source_width,
            layer->source_height, layer->x, layer->y, layer->shown_width, layer->shown_height,
            layer->transparency, layer->alpha, layer->turned, layer->front, layer->posts);
}

static void describe_scene(void) {
    u32 i;
    const layer_t *layer;
    for (i = 0; i < scene.shown_count; i++) {
        layer = &scene.shown[i];
        describe("layer", i + 1, layer);
        if (!is_drawable(layer))
            doubt("this framebuffer cannot be shown in the picture");
        if (layer->turned)
            doubt("this framebuffer is turned or mirrored, the picture shows it as it is stored");
        if (!is_mixed_simply(layer))
            doubt("this framebuffer is mixed in a way that this program does not know");
    }
    for (i = 0; i < scene.mixed_count; i++)
        describe("window in the front layer", i + 1, &scene.mixed[i]);
    fprintf(report, "%u half transparent pixels\n", half_transparent);
    fprintf(report, "compared with its windows: %u of %u pixels differ\n", different, compared);
}

/* Writing one file */
static int file;
static u8 file_buffer[65536];
static u32 file_used;

static void flush_file(void) {
    u32 done = 0;
    int n;
    while (done < file_used) {
        n = write(file, file_buffer + done, file_used - done);
        if (n <= 0) {
            fprintf(report, "%s cannot be written: %s\n", path, strerror(errno));
            _exit(finish(5, "the drive is full or gone"));
        }
        done += n;
    }
    file_used = 0;
    delay(1);
}

static void put(u32 value, u32 bytes) {
    for (; bytes; bytes--, value >>= 8) {
        if (file_used == sizeof file_buffer)
            flush_file();
        file_buffer[file_used++] = value;
    }
}

static void open_file(const char *name, const char *ending) {
    sprintf(path, "%s%s.%s", picture_name, name, ending);
    file = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (file < 0) {
        fprintf(report, "%s cannot be opened: %s\n", path, strerror(errno));
        _exit(finish(5, "the drive is full or gone"));
    }
    file_used = 0;
}

static void close_file(void) {
    flush_file();
    if (fsync(file) || close(file)) {
        fprintf(report, "%s cannot be finished: %s\n", path, strerror(errno));
        _exit(finish(5, "the drive is full or gone"));
    }
    fprintf(report, "saved %s\n", path);
    save_report();
}

/* Saves pixels as BMP: with 3 bytes per pixel, or with 4, which keeps the alpha values. */
static void save_bmp(const char *name, const u32 *pixels, u32 width, u32 height, u32 bytes) {
    enum { HEADERS = 54, INFO_HEADER = 40 };
    u32 padding = -(width * bytes) & 3, size = (width * bytes + padding) * height, x, y;
    open_file(name, "bmp");
    put('B' | 'M' << 8, 2);
    put(HEADERS + size, 4);
    put(0, 4);
    put(HEADERS, 4);
    put(INFO_HEADER, 4);
    put(width, 4);
    put(height, 4);
    put(1, 2);
    put(bytes * 8, 2);
    put(0, 4);
    put(size, 4);
    put(0, 16);
    /* the last row comes first */
    for (y = height; y--;) {
        for (x = 0; x < width; x++)
            put(pixels[y * width + x], bytes);
        put(0, padding);
    }
    close_file();
}

/* Saves a framebuffer that this program cannot draw as it lies in memory. */
static void save_raw(const char *name, const layer_t *layer) {
    u32 start = layer->address & ~0xfffu, first = layer->address - start;
    u32 end = first + layer->stride * layer->height, at;
    const u8 *memory;
    memory = end > LARGEST_RAW
                 ? MAP_FAILED
                 : mmap_device_memory(0, end, PROT_READ | PROT_NOCACHE, 0, start);
    if (memory == MAP_FAILED) {
        fprintf(report, "%x cannot be saved\n", layer->address);
        return;
    }
    open_file(name, "raw");
    for (at = first; at < end; at += 4)
        put(R32(memory + at), 4);
    close_file();
    munmap((void *)memory, end);
}

/* Saves the framebuffers with a fixed address, but not the empty ones. */
static u32 save_fixed_framebuffers(void) {
    static layer_t layer = {
        .width = WIDTH,
        .height = HEIGHT,
        .stride = WIDTH * 4,
        .format = RGBA8888,
        .source_width = WIDTH,
        .source_height = HEIGHT,
    };
    char name[16];
    u32 i, k, saved = 0;
    for (i = 0; i < COUNT(fixed_framebuffers); i++) {
        layer.address = fixed_framebuffers[i];
        sprintf(name, "_%x", layer.address);
        if (!copy_pixels(&layer, CHECK_PIXELS)) {
            fprintf(report, "%x cannot be mapped: %s\n", layer.address, strerror(errno));
            continue;
        }
        for (k = 1; k < PIXELS && CHECK_PIXELS[k] == CHECK_PIXELS[0]; k++)
            ;
        if (k == PIXELS) {
            fprintf(report, "%x has only one colour, not saved\n", layer.address);
            continue;
        }
        save_bmp(name, CHECK_PIXELS, WIDTH, HEIGHT, 4);
        saved++;
    }
    return saved;
}

static void save_layers(void) {
    char name[16];
    u32 i, count = 0;
    const layer_t *layer;
    for (i = 0; i < scene.shown_count + scene.mixed_count; i++) {
        int is_shown = i < scene.shown_count;
        u32 k = is_shown ? i : i - scene.shown_count;
        layer = is_shown ? &scene.shown[k] : &scene.mixed[k];
        sprintf(name, "_%u", ++count);
        if (is_drawable(layer))
            save_bmp(name, is_shown ? SHOWN_PIXELS(k) : MIXED_PIXELS(k), layer->source_width,
                     layer->source_height, 4);
        else
            save_raw(name, layer);
    }
}

static int is_on_drive(const char *name) {
    u32 length = strlen(name);
    return length > 7 && length < 200 && same(name, "/fs/U", 5);
}

/* Returns -1 if the text is not a number of seconds that is allowed. */
static int parse_delay(const char *text) {
    int seconds = 0;
    if (!*text)
        return -1;
    for (; *text; text++) {
        if (*text < '0' || *text > '9')
            return -1;
        seconds = seconds * 10 + (*text - '0');
        if (seconds > LONGEST_DELAY)
            return -1;
    }
    return seconds;
}

int main(int argc, char **argv) {
    const char *error;
    int seconds, save_all;
    catch_signals(on_fault, on_alarm);
    alarm(TIME_LIMIT);
    setprio(0, PRIORITY_LOW);
    if (getprio(0) != PRIORITY_LOW) {
        printf("priority could not be lowered, stopping\n");
        return 6;
    }
    seconds = argc > 3 ? parse_delay(argv[3]) : 0;
    save_all = argc == 5 && !strcmp(argv[4], "all");
    if (argc < 3 || argc > 5 || seconds < 0 || (argc == 5 && !save_all)) {
        printf("usage: screenshot report picture [seconds [all]]\n");
        return 2;
    }
    picture_name = argv[2];
    if (!is_on_drive(argv[1]) || !is_on_drive(picture_name)) {
        printf("report and picture must be on the USB drive\n");
        return 2;
    }
    report = fopen(argv[1], "w");
    if (!report) {
        printf("cannot open report\n");
        return 4;
    }
    fprintf(report, "screenshot 1.0\nwaiting %d s\n", seconds);
    save_report();
    alarm(seconds + TIME_LIMIT);
    while (seconds--)
        delay(1000);

    pictures = mmap(0, PICTURES_SIZE, PROT_READ | PROT_WRITE, MAP_PRIVATE_ANON, -1, 0, 0);
    if (pictures == MAP_FAILED)
        return finish(21, "no memory");
    error = find_server() ? capture() : "/bin/screen of version 0141 is not running";
    if (error) {
        fprintf(report, "ERROR: %s\n", error);
        save_report();
        return save_fixed_framebuffers()
                   ? finish(20, "no picture, only the framebuffers with a fixed address")
                   : finish(22, "nothing found");
    }
    describe_scene();
    save_report();
    save_bmp("", RESULT_PIXELS, WIDTH, HEIGHT, 3);
    if (doubts || save_all)
        save_layers();
    if (save_all)
        save_fixed_framebuffers();
    return finish(0, doubts ? "saved, but not sure" : "saved");
}
