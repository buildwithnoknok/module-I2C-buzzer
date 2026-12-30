#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) noknok
"""
test_i2c_commands.py -- host test of a module's I2C interrupt code (DEV-359).

Takes the REAL functions out of firmware/src/*_firmware.c (the I2C event interrupt, crc8 and the build_* answers),
compiles them with the PC's gcc against simulated CH32V003 registers and plays a brain on the bus: the standard
commands 0xB1 GET_VERSION, 0xB4 GET_ID and 0xB5 GET_PROTECTION, their order, and the module's normal read.
It does not test timing or real bus signals: that needs a module on a brain.

Same file in the Buzzer, Knob, LED Button and Display repos. Run from the repo root on a machine with gcc:
    python3 tools/test_i2c_commands.py            Exit 0 = passed.
"""
import glob, os, re, subprocess, sys, tempfile

SRC = [f for f in glob.glob("firmware/src/*_firmware.c")]
if len(SRC) != 1:
    sys.exit("run from the repo root (found %r)" % SRC)
src = open(SRC[0], encoding="utf-8").read()
src = re.sub(r"/\*.*?\*/|//[^\n]*", " ", src, flags=re.S)          # comments off
src = re.sub(r"[ \t]+$", "", src, flags=re.M)


def func(name):
    m = re.search(r"^(?:static )?(?:inline )?\w+ %s\([^;{]*\)\s*\{.*?^\}" % name, src, re.S | re.M)
    if not m:
        sys.exit("%s not found in %s" % (name, SRC[0]))
    return m[0]


defines = [l for l in re.findall(r"^#define .*(?<!\\)$", src, re.M) if "UID_ADDR" not in l and "BL_MAGIC" not in l]
state = re.search(r"^typedef enum[^;]*?\} DeviceState;", src, re.S | re.M)[0]
others = [t for t in re.findall(r"^typedef enum[^;]*?\} \w+;", src, re.S | re.M) if t != state]
variables = [l for l in re.findall(r"^static volatile [^\n]*;", src, re.M) if "(" not in l and "Note" not in l and "*" not in l]
if "g_w" in src:
    variables += re.findall(r"^static (?!volatile)[^\n(]*\bg_[wh]\b[^\n(]*;", src, re.M)
builders = [func(n) for n in re.findall(r"^static void (build_\w+_response)\(void\)\s*\{", src, re.M)]

C = """
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef struct { volatile uint32_t STAR1, STAR2, DATAR, CTLR1, CTLR2; } I2C_T;
typedef struct { volatile uint32_t OBR; } FL_T;
typedef struct { volatile uint16_t RDPR; } OB_T;
static I2C_T i2c; static FL_T fl; static OB_T ob;
#define I2C1 (&i2c)
#define FLASH (&fl)
#define OB (&ob)
#define FLASH_OBR_RDPRT 0x2u
#define I2C_STAR1_ADDR 0x02u
#define I2C_STAR1_STOPF 0x10u
#define I2C_STAR1_RXNE 0x40u
#define I2C_STAR1_TXE 0x80u
#define I2C_STAR2_TRA 0x04u
#define I2C_CTLR1_ACK 0x400u
#define I2C_CTLR1_PE 0x1u
#define __disable_irq()
#define __enable_irq()
static volatile uint8_t uid_mem[8] = {0xcd,0xab,0x6b,0xa8,0xbc,0xbd,0xf4,0x11};
#define UID_ADDR (uid_mem)
""" + "\n".join(defines + others + [state] + variables + [func("crc8")] + builders) + "\n" + \
    func("I2C1_EV_IRQHandler").replace("__attribute__((interrupt))", "") + """
static int bad;
static void ev(uint32_t s1, uint32_t s2) { i2c.STAR1 = s1; i2c.STAR2 = s2; I2C1_EV_IRQHandler(); i2c.STAR1 = 0; }
static void wr(const uint8_t *d, int n)
{
    ev(I2C_STAR1_ADDR, 0);
    for (int i = 0; i < n; i++) { i2c.DATAR = d[i]; ev(I2C_STAR1_RXNE, 0); }
    ev(I2C_STAR1_STOPF, 0);
}
static void rd(uint8_t *d, int n)          /* a read ends with a NACK: no STOP event in the slave */
{
    ev(I2C_STAR1_ADDR, I2C_STAR2_TRA);
    for (int i = 0; i < n; i++) { d[i] = (uint8_t)i2c.DATAR; ev(I2C_STAR1_TXE, I2C_STAR2_TRA); }
}
static void check(const char *what, int ok) { printf("%s  %s\\n", ok ? "ok  " : "FAIL", what); if (!ok) bad++; }
static void cmd(uint8_t c) { wr(&c, 1); }
static int is(const uint8_t *a, uint8_t x, uint8_t y, uint8_t z) { return a[0] == x && a[1] == y && a[2] == z; }

int main(void)
{
    uint8_t b[12], n0[12], id[10];
    const uint8_t ver[4] = {PROTOCOL_VERSION, FW_VERSION_MAJOR, FW_VERSION_MINOR, FW_VERSION_PATCH};
    fl.OBR = 0x3FC; ob.RDPR = 0x5AA5;
    memcpy(id, (const void *)uid_mem, 8); id[8] = MODULE_TYPE; id[9] = crc8(id, 9);

    dev_state = DEV_ENUM_READY;
    rd(b, 10); check("staging address: read gives the identity", !memcmp(b, id, 10));
    cmd(0xB5); rd(b, 10); check("staging address: 0xB5 changes nothing", !memcmp(b, id, 10) && !prot_pending);

    dev_state = DEV_ASSIGNED;
    rd(n0, 6);
    cmd(0xB5); rd(b, 3); check("0xB5, not protected: B5 01 FE", is(b, 0xB5, 0x01, 0xFE));
    rd(b, 6); check("the read after it is the normal one again", !memcmp(b, n0, 6));
    check("0xB5 does not reach the main loop", !cmd_ready);
    fl.OBR |= FLASH_OBR_RDPRT; ob.RDPR = 0x00FF;
    cmd(0xB5); rd(b, 3); check("0xB5, protected: B5 02 FD (asked live)", is(b, 0xB5, 0x02, 0xFD));
    fl.OBR &= ~FLASH_OBR_RDPRT;
    cmd(0xB5); rd(b, 3); check("protection set, active after the next reset: B5 02 FD", is(b, 0xB5, 0x02, 0xFD));
    fl.OBR |= FLASH_OBR_RDPRT; ob.RDPR = 0x5AA5;
    cmd(0xB5); rd(b, 3); check("protection removed, still active until the reset: B5 02 FD", is(b, 0xB5, 0x02, 0xFD));
    fl.OBR &= ~FLASH_OBR_RDPRT;
    cmd(0xB5); rd(b, 6); check("reading too many bytes gives zeros", is(b, 0xB5, 0x01, 0xFE) && !b[3] && !b[4] && !b[5]);

    cmd(0xB1); rd(b, 4); check("0xB1 GET_VERSION unchanged", !memcmp(b, ver, 4));
    cmd(0xB4); rd(b, 10); check("0xB4 GET_ID unchanged", !memcmp(b, id, 10));
    cmd(0xB5); cmd(0xB1); rd(b, 4); check("0xB5 not fetched, then 0xB1: the version", !memcmp(b, ver, 4));
    cmd(0xB5); cmd(0xB4); rd(b, 10); check("0xB5 not fetched, then 0xB4: the identity", !memcmp(b, id, 10));
    cmd(0xB4); cmd(0xB5); rd(b, 3); check("0xB4 not fetched, then 0xB5: the protection", is(b, 0xB5, 0x01, 0xFE));
    rd(b, 10); cmd(0xB1); cmd(0xB5); rd(b, 3); check("0xB1 not fetched, then 0xB5: the protection", is(b, 0xB5, 0x01, 0xFE));
    rd(b, 10); rd(b, 6); check("normal read at the end", !memcmp(b, n0, 6) && !cmd_ready);
    { uint8_t two[2] = {0xB5, 0x00}; wr(two, 2); rd(b, 6); check("0xB5 with a second byte is not the command", !memcmp(b, n0, 6)); }
    printf("RESULT %s: %s\\n", bad ? "FAIL" : "PASS", FILE_NAME);
    return bad != 0;
}
""".replace("FILE_NAME", '"%s %s"' % (os.path.basename(SRC[0]), ".".join(re.search(r"#define FW_VERSION_%s\s+(\d+)" % p, src)[1] for p in ("MAJOR", "MINOR", "PATCH"))))

with tempfile.TemporaryDirectory() as d:
    c, exe = os.path.join(d, "t.c"), os.path.join(d, "t")
    open(c, "w", encoding="utf-8").write(C)
    r = subprocess.run(["gcc", "-std=gnu11", "-w", "-Wno-attributes", "-o", exe, c], capture_output=True, text=True)
    if r.returncode:
        sys.exit("does not compile:\n" + r.stderr[:3000])
    sys.exit(subprocess.run([exe]).returncode)
