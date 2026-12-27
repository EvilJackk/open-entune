/* pcscreen: runs in the emulated unit. Switches on the 800x480 display of the QEMU board, draws a
   test page and follows the mouse and keyboard of the PC. It shows that a program under the unit's
   own kernel can have a picture in a PC window and get clicks. Not for a real unit. */
#include "../../programs/src/unit.h"

// clang-format off
extern int ThreadCtl(int, void *);
// clang-format on

#define WIDTH 800
#define HEIGHT 480
#define CURSOR_SIZE 12

/* devices of the board */
#define FRAMEBUFFER 0x18000000u
#define LCD 0x1c1f0000      /* PL111 display controller */
#define KEYBOARD 0x1c060000 /* PL050 keyboard and mouse interface */
#define MOUSE 0x1c070000

/* registers of the keyboard and mouse interface, in words */
enum { PORT_CONTROL, PORT_STATUS, PORT_DATA, PORT_CLOCK };

#define PORT_ENABLE 4
#define PORT_RECEIVED 0x10
#define PORT_CAN_SEND 0x40
#define SEND_REPORTS 0xf4 /* PS/2 command */
#define PS2_ACK 0xfa

/* four buttons in a row */
#define BUTTONS 4
#define BUTTON_X(i) (40 + 190 * (i))
#define BUTTON_Y 180
#define BUTTON_WIDTH 150
#define BUTTON_HEIGHT 120

#define _NTO_TCTL_IO 1 /* permission to touch hardware */

static volatile u32 *framebuffer, *lcd, *keyboard, *mouse;

static void fill_box(int x, int y, int width, int height, u32 color) {
    for (int j = y; j < y + height; j++)
        for (int i = x; i < x + width; i++)
            if (i >= 0 && j >= 0 && i < WIDTH && j < HEIGHT)
                framebuffer[j * WIDTH + i] = color;
}

static int cursor_x = WIDTH / 2, cursor_y = HEIGHT / 2;
static u32 under_cursor[CURSOR_SIZE * CURSOR_SIZE];

/* Draws the cursor, a triangle, or puts back what was under it. */
static void show_cursor(int on) {
    for (int j = 0; j < CURSOR_SIZE; j++)
        for (int i = 0; i < CURSOR_SIZE - j; i++) {
            int x = cursor_x + i, y = cursor_y + j;
            if (x >= WIDTH || y >= HEIGHT)
                continue;
            if (on) {
                under_cursor[j * CURSOR_SIZE + i] = framebuffer[y * WIDTH + x];
                framebuffer[y * WIDTH + x] = 0xffffff;
            } else {
                framebuffer[y * WIDTH + x] = under_cursor[j * CURSOR_SIZE + i];
            }
        }
}

static void start_port(volatile u32 *port, int command) {
    port[PORT_CLOCK] = 1;
    port[PORT_CONTROL] = PORT_ENABLE;
    while (!(port[PORT_STATUS] & PORT_CAN_SEND))
        delay(1);
    port[PORT_DATA] = command;
}

int main(void) {
    static u8 system_name[1400];
    u8 packet[3];
    int received = 0, was_down = 0, clicks = 0;
    ThreadCtl(_NTO_TCTL_IO, 0);
    framebuffer = mmap_device_memory(0, WIDTH * HEIGHT * 4, PROT_READ | PROT_WRITE, 0, FRAMEBUFFER);
    lcd = mmap_device_memory(0, 4096, PROT_READ | PROT_WRITE, 0, LCD);
    keyboard = mmap_device_memory(0, 4096, PROT_READ | PROT_WRITE, 0, KEYBOARD);
    mouse = mmap_device_memory(0, 4096, PROT_READ | PROT_WRITE, 0, MOUSE);
    if (framebuffer == MAP_FAILED || lcd == MAP_FAILED || keyboard == MAP_FAILED ||
        mouse == MAP_FAILED) {
        printf("cannot map\n");
        return 1;
    }

    /* horizontal and vertical timing, clock, address, then: on, 24 bits per pixel, color */
    lcd[0] = ((WIDTH / 16 - 1) << 2) | (20 << 8) | (20 << 16) | (20 << 24);
    lcd[1] = (HEIGHT - 1) | (3 << 10) | (5 << 16) | (5 << 24);
    lcd[2] = (1 << 26) | ((WIDTH - 1) << 16);
    lcd[4] = FRAMEBUFFER;
    lcd[6] = 1 | (1 << 8) | (5 << 1) | (1 << 5) | (1 << 11);

    for (int y = 0; y < HEIGHT; y++)
        for (int x = 0; x < WIDTH; x++)
            framebuffer[y * WIDTH + x] = ((x * 160 / WIDTH) << 16) | ((y * 120 / HEIGHT) << 8) | 70;
    for (int i = 0; i < BUTTONS; i++)
        fill_box(BUTTON_X(i), BUTTON_Y, BUTTON_WIDTH, BUTTON_HEIGHT,
                 (u32[]){0xc03030, 0x30a040, 0x3060d0, 0xd0a020}[i]);
    uname(system_name);
    printf("pcscreen: picture on, kernel %s %s\n", (char *)system_name,
           (char *)system_name + 2 * 257);
    fflush(0);
    start_port(mouse, SEND_REPORTS);
    start_port(keyboard, SEND_REPORTS);
    show_cursor(1);

    for (;;) {
        while (mouse[PORT_STATUS] & PORT_RECEIVED) {
            int byte = mouse[PORT_DATA] & 255;
            /* bit 3 is always set in the first byte of a packet */
            if (received == 0 && !(byte & 8))
                continue;
            packet[received++] = byte;
            if (received < 3)
                continue;
            received = 0;
            if (packet[0] == PS2_ACK)
                continue;
            int dx = packet[1] - ((packet[0] & 0x10) ? 256 : 0);
            int dy = packet[2] - ((packet[0] & 0x20) ? 256 : 0);
            show_cursor(0);
            cursor_x += dx;
            cursor_y -= dy;
            if (cursor_x < 0)
                cursor_x = 0;
            if (cursor_y < 0)
                cursor_y = 0;
            if (cursor_x >= WIDTH)
                cursor_x = WIDTH - 1;
            if (cursor_y >= HEIGHT)
                cursor_y = HEIGHT - 1;
            if ((packet[0] & 1) && !was_down) {
                int button = -1;
                for (int i = 0; i < BUTTONS; i++)
                    if (cursor_x >= BUTTON_X(i) && cursor_x < BUTTON_X(i) + BUTTON_WIDTH &&
                        cursor_y >= BUTTON_Y && cursor_y < BUTTON_Y + BUTTON_HEIGHT)
                        button = i;
                printf("click %d at %d,%d button %d\n", ++clicks, cursor_x, cursor_y, button);
                fflush(0);
                if (button >= 0)
                    fill_box(BUTTON_X(button), 320, BUTTON_WIDTH, 20, 0xffffff);
            }
            was_down = packet[0] & 1;
            show_cursor(1);
        }
        while (keyboard[PORT_STATUS] & PORT_RECEIVED) {
            printf("key code %02x\n", keyboard[PORT_DATA] & 255);
            fflush(0);
        }
        delay(10);
    }
}
