// Linux host for the stock DOOM engine: steps it on a virtual clock and exports each frame with its true labels.
// The engine is not modified; labels come from the renderer's own tables after each frame.
#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include "d_loop.h"
#include "doomgeneric.h"
#include "doomstat.h"
#include "g_game.h"
#include "i_video.h"
#include "p_local.h"
#include "r_bsp.h"
#include "r_draw.h"
#include "r_local.h"
#include "r_state.h"
#include "r_things.h"
#include "tables.h"
#include "w_wad.h"

#define W 320
#define VIEW_H 168
#define MAX_KEYS 256
#define PLAYER_MAX_STEP (24 * FRACUNIT)
#define PLAYER_HEIGHT (56 * FRACUNIT)
#define WEAPON_ID 255

extern fixed_t projection;
extern boolean menuactive;
extern void (*colfunc)(void);
extern void (*basecolfunc)(void);
extern void (*fuzzcolfunc)(void);
extern int firstspritelump;
extern int numtextures, numflats, *texturetranslation, *flattranslation;

enum LineKind { WALL = 0, DOOR = 1, LOCKED_DOOR = 2, SWITCH = 3, EXIT_SWITCH = 4, LEDGE = 5 };

typedef struct {
    float x, y, z, angle, momx, momy;
    int health, armor, ammo, weapon, keys;
    int leveltime, episode, map, in_level, menu, dead, kills, items, secrets, sector_special, damagecount;
    int forwardmove, sidemove, angleturn, onground, playing;
} State;

typedef struct {
    char name[8];
    float depth, gx, gy;
    int flags, x1, x2, y1, y2, pixels;
} Sprite;

static unsigned clock_ms;
static unsigned char palette_index[W * 200];
static unsigned char masks[VIEW_H][W];
static float wall_depth[W], block_depth[W], drop_depth[W];
static unsigned char wall_kind[W], block_kind[W];
static int wall_top[W], wall_bottom[W];
static Sprite visible[MAXVISSPRITES];
static int sprite_count;
static struct { int pressed; unsigned char code; } key_queue[MAX_KEYS];
static int key_head, key_tail;
static lighttable_t tags[MAXVISSPRITES];

void DG_Init(void) {}
void DG_SleepMs(uint32_t ms) { clock_ms += ms; }
uint32_t DG_GetTicksMs(void) { return clock_ms; }
void DG_SetWindowTitle(const char* title) { (void)title; }
void DG_DrawFrame(void) {}
int DG_GetKey(int* pressed, unsigned char* code) {
    if (key_head == key_tail) return 0;
    *pressed = key_queue[key_head].pressed;
    *code = key_queue[key_head].code;
    key_head = (key_head + 1) % MAX_KEYS;
    return 1;
}

extern char** textures;  // r_data.c: every texture starts with its 8-character name

static int line_purpose(const line_t* line, int remote_door) {
    switch (line->special) {
        case 11: case 51: return EXIT_SWITCH;
        case 26: case 27: case 28: case 32: case 33: case 34: case 99: case 133: case 134: case 135: case 136: case 137:
            return LOCKED_DOOR;
        case 1: case 31: case 117: case 118: return DOOR;
        case 7: case 9: case 14: case 15: case 18: case 20: case 21: case 23: case 29: case 41: case 42: case 43: case 45:
        case 49: case 50: case 55: case 60: case 61: case 62: case 63: case 64: case 65: case 66: case 67: case 68: case 69:
        case 70: case 71: case 101: case 102: case 103: case 111: case 112: case 113: case 114: case 115: case 116: case 122:
        case 123: case 127: case 131: case 132: case 138: case 139: case 140: return SWITCH;
        default: return remote_door ? DOOR : WALL;
    }
}

// What differs between games: the texture names doors are drawn with and the floors that look like slime (games.py).
#define LOOK_LIMIT 16
static char door_words[LOOK_LIMIT][9] = {"DOOR"};
static int door_count = 1, slime_flats[LOOK_LIMIT], slime_count = -1;
static char switch_words[LOOK_LIMIT][9];
static int switch_count;

static int drawn_as(const line_t* line, const char* word) {
    const side_t* side = &sides[line->sidenum[0]];
    const int faces[] = {side->toptexture, side->midtexture, side->bottomtexture};
    for (int i = 0; i < 3; i++) {
        char name[9] = {0};
        if (faces[i] <= 0) continue;
        memcpy(name, textures[faces[i]], 8);
        if (strstr(name, word)) return 1;
    }
    return 0;
}

// With switch art named, a switch counts only where that art is what the picture shows.
static int drawn_as_switch(const line_t* line) {
    const side_t* side = &sides[line->sidenum[0]];
    const int faces[] = {side->toptexture, side->midtexture, side->bottomtexture};
    if (!switch_count) return drawn_as(line, "SW1") || drawn_as(line, "SW2");
    for (int i = 0; i < 3; i++) {
        const char* name = faces[i] > 0 ? textures[texturetranslation[faces[i]]] : "";
        if (strncmp(name, "SW1", 3) && strncmp(name, "SW2", 3)) continue;
        for (int j = 0; j < switch_count; j++)
            if (!strncmp(name + 3, switch_words[j], 5)) return 1;
    }
    return 0;
}

// Secret doors and lifts that work by pushing the wall look like any other wall, so a picture cannot tell them apart.
static int line_kind(const line_t* line, int remote_door) {
    const int kind = line_purpose(line, remote_door);
    if (kind == DOOR || kind == LOCKED_DOOR) {
        for (int i = 0; i < door_count; i++)
            if (drawn_as(line, door_words[i])) return kind;
        return WALL;
    }
    if ((kind == SWITCH || kind == EXIT_SWITCH) && !drawn_as_switch(line)) return WALL;
    return kind;
}

extern visplane_t visplanes[];
extern visplane_t* lastvisplane;
static unsigned char slime[42][80];

static void label_walls(void) {
    memset(wall_depth, 0, sizeof wall_depth);
    memset(block_depth, 0, sizeof block_depth);
    memset(drop_depth, 0, sizeof drop_depth);
    memset(wall_kind, 0, sizeof wall_kind);
    memset(block_kind, 0, sizeof block_kind);
    for (drawseg_t* s = drawsegs; s < ds_p; s++) {
        if (!s->curline) continue;
        const sector_t* f = s->curline->frontsector;
        const sector_t* b = s->curline->backsector;
        const line_t* line = s->curline->linedef;
        const int one_sided = !b;
        const int closed = b && (b->ceilingheight <= b->floorheight || b->ceilingheight <= f->floorheight ||
                                 b->floorheight >= f->ceilingheight);
        int blocks = one_sided || closed || (line->flags & ML_BLOCKING);
        int kind = line_kind(line, closed && b->tag);
        if (!blocks) {
            const fixed_t floor = b->floorheight > f->floorheight ? b->floorheight : f->floorheight;
            const fixed_t ceiling = b->ceilingheight < f->ceilingheight ? b->ceilingheight : f->ceilingheight;
            if (b->floorheight - f->floorheight > PLAYER_MAX_STEP || ceiling - floor < PLAYER_HEIGHT) {
                blocks = 1;
                if (kind == WALL) kind = LEDGE;
            }
        }
        // A step down too tall to climb back up: what lies below may not be in the picture at all.
        if (!blocks && f->floorheight - b->floorheight > PLAYER_MAX_STEP) {
            for (int x = s->x1; x <= s->x2 && x < W; x++) {
                const float scale = (float)s->scale1 + (float)s->scalestep * (float)(x - s->x1);
                if (x < 0 || scale <= 0) continue;
                const float z = (float)projection / scale;
                if (drop_depth[x] == 0 || z < drop_depth[x]) drop_depth[x] = z;
            }
        }
        // What fills the picture at eye height: solid walls, grates, tall ledges and low ceilings.
        const int hides_eye_level = one_sided || closed || (blocks && s->maskedtexturecol) || b->floorheight >= viewz ||
                                    b->ceilingheight <= viewz;
        if (!blocks && !hides_eye_level) continue;
        for (int x = s->x1; x <= s->x2 && x < W; x++) {
            const float scale = (float)s->scale1 + (float)s->scalestep * (float)(x - s->x1);
            if (x < 0 || scale <= 0) continue;
            const float z = (float)projection / scale;
            if (blocks && (block_depth[x] == 0 || z < block_depth[x])) { block_depth[x] = z; block_kind[x] = kind; }
            if (hides_eye_level && (wall_depth[x] == 0 || z < wall_depth[x])) {
                wall_depth[x] = z;
                wall_kind[x] = kind;
                wall_top[x] = (int)(viewheight / 2 - (f->ceilingheight - viewz) / 65536.f * scale / 65536.f);
                wall_bottom[x] = (int)(viewheight / 2 - (f->floorheight - viewz) / 65536.f * scale / 65536.f);
            }
        }
    }
}

// Column drawer that records which sprite owns each pixel instead of drawing it.
static void mask_column(void) {
    const ptrdiff_t tag = dc_colormap - tags;
    const unsigned char id = (tag >= 0 && tag < MAXVISSPRITES) ? (unsigned char)(tag + 1) : WEAPON_ID;
    if (dc_x < 0 || dc_x >= W) return;
    for (int y = dc_yl < 0 ? 0 : dc_yl; y <= dc_yh && y < VIEW_H; y++) masks[y][dc_x] = id;
}

static void skip_column(void) {}

// Walk the level again from the same viewpoint so the tables, including see-through grates, are fresh for the mask pass.
static void rebuild_tables(void) {
    void (*const saved)(void) = colfunc;
    colfunc = skip_column;
    validcount++;
    R_ClearClipSegs();
    R_ClearDrawSegs();
    R_ClearPlanes();
    R_ClearSprites();
    R_RenderBSPNode(numnodes - 1);
    colfunc = saved;
}

static void label_sprites(void) {
    void (*const saved)(void) = basecolfunc;
    void (*const fuzz)(void) = fuzzcolfunc;
    memset(masks, 0, sizeof masks);
    sprite_count = (int)(vissprite_p - vissprites);
    for (int i = 0; i < sprite_count; i++) {
        vissprite_t* v = &vissprites[i];
        Sprite* s = &visible[i];
        memset(s, 0, sizeof *s);
        memcpy(s->name, lumpinfo[v->patch + firstspritelump].name, 8);
        s->depth = (float)projection / (float)v->scale;
        s->gx = v->gx / 65536.f;
        s->gy = v->gy / 65536.f;
        s->flags = v->mobjflags;
        s->x1 = W; s->y1 = VIEW_H; s->x2 = s->y2 = -1;
        v->colormap = &tags[i];
    }
    colfunc = basecolfunc = fuzzcolfunc = mask_column;
    R_DrawMasked();
    colfunc = basecolfunc = saved;
    fuzzcolfunc = fuzz;
    for (int y = 0; y < VIEW_H; y++)
        for (int x = 0; x < W; x++) {
            const int id = masks[y][x];
            if (id == 0 || id == WEAPON_ID) continue;
            Sprite* s = &visible[id - 1];
            s->pixels++;
            if (x < s->x1) s->x1 = x;
            if (x > s->x2) s->x2 = x;
            if (y < s->y1) s->y1 = y;
            if (y > s->y2) s->y2 = y;
        }
}

// Copies the next word of a space-separated list, cut to a lump name's 8 characters. Returns what follows it, or 0 at the end.
static const char* next_word(const char* list, char* word) {
    int n = 0;
    memset(word, 0, 9);
    while (*list == ' ') list++;
    if (!*list) return 0;
    for (; *list && *list != ' '; list++)
        if (n < 8) word[n++] = *list;
    return list;
}

// Space-separated door texture words, slime floor names and the switch art env_swap_switches may draw, named without
// SW1 or SW2; none means all of it. Call after env_init. Words past LOOK_LIMIT and floors the WAD lacks are left out.
// Returns how many of each it kept, as switches * 65536 + doors * 256 + floors.
int env_set_look(const char* doors, const char* slime_names, const char* switches) {
    char word[9];
    door_count = slime_count = switch_count = 0;
    while (switches && switch_count < LOOK_LIMIT && (switches = next_word(switches, word))) memcpy(switch_words[switch_count++], word, 9);
    while (doors && door_count < LOOK_LIMIT && (doors = next_word(doors, word))) memcpy(door_words[door_count++], word, 9);
    while (slime_names && slime_count < LOOK_LIMIT && (slime_names = next_word(slime_names, word)))
        if (W_CheckNumForName(word) >= 0) slime_flats[slime_count++] = R_FlatNumForName(word);
    return switch_count * 65536 + door_count * 256 + slime_count;
}

// Where green slime shows: visible pixels in each 4x4 cell. The floor's texture is what a picture can reveal, not its damage.
static void label_slime(void) {
    if (slime_count < 0) env_set_look("DOOR", "NUKAGE1 NUKAGE2 NUKAGE3", 0);
    memset(slime, 0, sizeof slime);
    for (const visplane_t* p = visplanes; p < lastvisplane; p++) {
        int is_slime = 0;
        for (int i = 0; i < slime_count; i++) is_slime |= p->picnum == slime_flats[i];
        if (!is_slime || p->height >= viewz) continue;
        for (int x = p->minx; x <= p->maxx; x++)
            for (int y = p->top[x]; y <= p->bottom[x] && y < viewheight; y++)
                if (!masks[y][x]) slime[y / 4][x / 4]++;
    }
}

const unsigned char* env_slime(void) { return &slime[0][0]; }

static int no_monsters;
// For diagnosis flights only: an empty level shows where the route fails without the fighting getting in the way.
void env_no_monsters(void) { no_monsters = 1; }

int deh_apply(const char* text, size_t size, char* why, size_t why_size);
static char init_error[200];

const char* env_error(void) { return init_error; }

// Chex Quest is DOOM's program with chex.deh applied, and is told by its file name, as the engine tells it.
static int patch_chex(const char* wad) {
    static char text[65536], why[120];
    char path[1024];
    const char* name = strrchr(wad, '/');
    name = name ? name + 1 : wad;
    if (strcasecmp(name, "chex.wad"))
        return 0;
    if (snprintf(path, sizeof path, "%.*schex.deh", (int)(name - wad), wad) >= (int)sizeof path)
        return snprintf(init_error, sizeof init_error, "the path to chex.wad is too long"), 1;
    FILE* f = fopen(path, "rb");
    size_t size = f ? fread(text, 1, sizeof text, f) : 0;
    int bad = !f || ferror(f) || size == sizeof text;
    if (f)
        fclose(f);
    if (bad)
        return snprintf(init_error, sizeof init_error, "%s is needed beside chex.wad and is missing, unreadable or over %d bytes", path, (int)sizeof text - 1), 1;
    int line = deh_apply(text, size, why, sizeof why);
    if (line)
        snprintf(init_error, sizeof init_error, "%.40s line %d: %s", path + (strlen(path) > 40 ? strlen(path) - 40 : 0), line, why);
    return line;
}

// Returns 0 once the engine is running, else nonzero with the reason in env_error().
int env_init(const char* wad, int episode, int map, int skill) {
    static char e[4], m[4], k[4];
    static char* argv[] = {"doom", "-iwad", 0, "-nosound", "-skill", k, "-warp", e, m, 0, 0};
    if (no_monsters) argv[9] = "-nomonsters";
    if (patch_chex(wad))
        return 1;
    argv[2] = strdup(wad);
    snprintf(e, sizeof e, "%d", episode);
    snprintf(m, sizeof m, "%d", map);
    snprintf(k, sizeof k, "%d", skill);
    singletics = true;  // one game tic per frame, as DoomEngine runs it on the Teensy
    doomgeneric_Create((episode ? 9 : 4) + (episode && no_monsters), argv);  // without a level it runs the demo loop, as the Teensy does at boot
    return 0;
}

void env_key(int pressed, int code) {
    key_queue[key_tail].pressed = pressed;
    key_queue[key_tail].code = (unsigned char)code;
    key_tail = (key_tail + 1) % MAX_KEYS;
}

// Advance the virtual clock and render one frame. Label extraction is optional because it costs a second sprite pass.
void env_step(int ms, int labels) {
    clock_ms += ms;
    doomgeneric_Tick();
    memcpy(palette_index, I_VideoBuffer, sizeof palette_index);
    if (labels && gamestate == GS_LEVEL && players[consoleplayer].mo && !automapactive) {
        rebuild_tables();
        label_walls();
        label_sprites();
        label_slime();
    }
}

void env_state(State* s) {
    const player_t* p = &players[consoleplayer];
    memset(s, 0, sizeof *s);
    s->episode = gameepisode; s->map = gamemap; s->leveltime = leveltime; s->menu = menuactive;
    s->in_level = gamestate == GS_LEVEL && p->mo != NULL;
    s->playing = s->in_level && usergame;
    if (!s->in_level) return;
    s->x = p->mo->x / 65536.f; s->y = p->mo->y / 65536.f; s->z = p->mo->z / 65536.f;
    s->angle = p->mo->angle * (float)(6.283185307179586 / 4294967296.0);
    s->momx = p->mo->momx / 65536.f; s->momy = p->mo->momy / 65536.f;
    s->onground = p->mo->z <= p->mo->floorz;
    s->health = p->health; s->armor = p->armorpoints; s->weapon = p->readyweapon;
    s->ammo = weaponinfo[p->readyweapon].ammo == am_noammo ? -1 : p->ammo[weaponinfo[p->readyweapon].ammo];
    for (int i = 0; i < NUMCARDS; i++) s->keys |= (p->cards[i] ? 1 : 0) << i;
    s->dead = p->playerstate != PST_LIVE;
    s->kills = p->killcount; s->items = p->itemcount; s->secrets = p->secretcount; s->damagecount = p->damagecount;
    s->sector_special = p->mo->subsector->sector->special;
    s->forwardmove = p->cmd.forwardmove; s->sidemove = p->cmd.sidemove; s->angleturn = p->cmd.angleturn;
}

void env_new_game(int skill, int episode, int map) { G_DeferedInitNew(skill, episode, map); }

// Swap every full-height wall texture and every floor for a random other one, so the network cannot lean on familiar levels.
void env_shuffle_textures(unsigned seed) {
    int full[2048], n = 0;
    srand(seed);
    for (int i = 1; i < numtextures && n < 2048; i++)
        if (textureheight[i] == 128 * FRACUNIT) full[n++] = i;
    for (int i = 1; i < numtextures; i++) texturetranslation[i] = seed && n ? full[rand() % n] : i;
    // The renderer reads see-through walls as pictures with holes, which the other textures are not.
    for (int i = 0; seed && i < numlines; i++)
        for (int side = 0; (lines[i].flags & ML_TWOSIDED) && side < 2; side++)
            if (lines[i].sidenum[side] != -1) texturetranslation[sides[lines[i].sidenum[side]].midtexture] = sides[lines[i].sidenum[side]].midtexture;
    for (int i = 0; i < numflats; i++) flattranslation[i] = seed && i != skyflatnum ? rand() % numflats : i;
}

// Draw each kind of switch with the art of another, so that a level with few switches still shows them all.
void env_swap_switches(unsigned seed) {
    int off[64], on[64], n = 0, m = 0;
    srand(seed);
    for (int i = 1; i < numtextures; i++) {
        const char* name = textures[i];
        int drawn = !switch_count;
        for (int j = 0; j < switch_count; j++) drawn |= !strncmp(name + 3, switch_words[j], 5);
        if (drawn && !strncmp(name, "SW1", 3) && n < 64) off[n++] = i;
        if (drawn && !strncmp(name, "SW2", 3) && m < 64) on[m++] = i;
    }
    for (int i = 1; i < numtextures; i++)
        if (n && !strncmp(textures[i], "SW1", 3)) texturetranslation[i] = off[rand() % n];
    for (int i = 1; i < numtextures; i++)
        if (m && !strncmp(textures[i], "SW2", 3)) texturetranslation[i] = on[rand() % m];
}

void env_bounds(float* box) {
    box[0] = box[1] = 1e9f; box[2] = box[3] = -1e9f;
    for (int i = 0; i < numvertexes; i++) {
        const float x = vertexes[i].x / 65536.f, y = vertexes[i].y / 65536.f;
        if (x < box[0]) box[0] = x;
        if (y < box[1]) box[1] = y;
        if (x > box[2]) box[2] = x;
        if (y > box[3]) box[3] = y;
    }
}

int env_vertex_count(void) { return numvertexes; }
void env_vertex(int i, float* xy) { xy[0] = vertexes[i].x / 65536.f; xy[1] = vertexes[i].y / 65536.f; }

int env_line_count(void) { return numlines; }
// Kind of a wall segment, its middle and the unit vector pointing out of its front, where a player can use it.
int env_line(int i, float* out) {
    const line_t* l = &lines[i];
    const float dx = l->dx / 65536.f, dy = l->dy / 65536.f, n = sqrtf(dx * dx + dy * dy);
    out[0] = l->v1->x / 65536.f + dx / 2; out[1] = l->v1->y / 65536.f + dy / 2;
    out[2] = n > 0 ? dy / n : 0; out[3] = n > 0 ? -dx / n : 0;
    return line_kind(l, 0);
}

// Move the player for data collection. Returns 0 when the spot is outside the level or does not fit the player.
int env_teleport(float x, float y, float angle) {
    player_t* p = &players[consoleplayer];
    const fixed_t fx = (fixed_t)(x * 65536.f), fy = (fixed_t)(y * 65536.f);
    if (gamestate != GS_LEVEL || !p->mo) return 0;
    const subsector_t* ss = R_PointInSubsector(fx, fy);
    for (int i = 0; i < ss->numlines; i++)
        if (R_PointOnSegSide(fx, fy, &segs[ss->firstline + i])) return 0;
    if (ss->sector->ceilingheight - ss->sector->floorheight < PLAYER_HEIGHT) return 0;
    if (!P_CheckPosition(p->mo, fx, fy) || !P_TeleportMove(p->mo, fx, fy)) return 0;
    p->mo->z = p->mo->floorz;
    p->mo->momx = p->mo->momy = p->mo->momz = 0;
    p->mo->angle = (angle_t)(int64_t)(angle * (4294967296.0 / 6.283185307179586));
    p->viewz = p->mo->z + p->viewheight;
    return 1;
}

void env_set_player(int health, int armor, int weapon, int ammo) {
    player_t* p = &players[consoleplayer];
    if (!p->mo) return;
    p->health = p->mo->health = health;
    p->armorpoints = armor;
    if (weapon >= 0) { p->weaponowned[weapon] = true; if (p->readyweapon != weapon) p->pendingweapon = weapon; }
    for (int i = 0; i < NUMAMMO; i++) p->ammo[i] = ammo < p->maxammo[i] ? ammo : p->maxammo[i];
}

const unsigned char* env_pixels(void) { return palette_index; }
const unsigned char* env_masks(void) { return &masks[0][0]; }
const float* env_wall_depth(void) { return wall_depth; }
const float* env_block_depth(void) { return block_depth; }
const float* env_drop_depth(void) { return drop_depth; }
const unsigned char* env_wall_kind(void) { return wall_kind; }
const unsigned char* env_block_kind(void) { return block_kind; }
const int* env_wall_top(void) { return wall_top; }
const int* env_wall_bottom(void) { return wall_bottom; }
const Sprite* env_sprites(void) { return visible; }
int env_sprite_count(void) { return sprite_count; }
