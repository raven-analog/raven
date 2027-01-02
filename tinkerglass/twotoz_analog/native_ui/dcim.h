/*
 * dcim — DJI's recordings on the SD card: DCIM/<folder>/DJI_nnnn.MOV, as its media service names them.
 *
 * In order of name, never of time: the goggles' clock can go back when they are switched on, and older files are then
 * newer than those of now. The place and the names are from tinkerglass-org/tinkerglass-mod-analog (contract.json,
 * record.c, commit bae86d2).
 *
 * SPDX-License-Identifier: AGPL-3.0-or-later
 */
#ifndef RK_DCIM_H
#define RK_DCIM_H

#include <dirent.h>
#include <stdio.h>
#include <string.h>

#define DCIM_CARD "/mnt/media_rw/sdcard0"
#define DCIM_NAME 64            /* "100MEDIA/DJI_0001.MOV" */

/* The recordings named after `after`: how many there are, the first `most` in names[] and the last one in `last`, which
 * stays as it is when there is none (both may be NULL). -1: no such folder, so no card. */
static inline int dcim_list(const char *dcim, const char *after, char (*names)[DCIM_NAME], int most, char last[DCIM_NAME])
{
    int n = 0;
    char best[DCIM_NAME] = "";
    struct dirent *d, *e;
    DIR *top = opendir(dcim);
    if (!top) return -1;
    while ((d = readdir(top))) {
        char dir[400], name[DCIM_NAME];
        if (d->d_name[0] == '.' || strlen(d->d_name) > 23) continue;
        snprintf(dir, sizeof dir, "%.300s/%.23s", dcim, d->d_name);
        DIR *sub = opendir(dir);
        while (sub && (e = readdir(sub))) {
            const size_t l = strlen(e->d_name);
            if (l < 9 || l > 39 || strncmp(e->d_name, "DJI_", 4) || strcmp(e->d_name + l - 4, ".MOV")) continue;
            snprintf(name, sizeof name, "%.23s/%.39s", d->d_name, e->d_name);
            if (strcmp(name, after) <= 0) continue;
            if (names && n < most) memcpy(names[n], name, sizeof name);
            n++;
            if (strcmp(name, best) > 0) memcpy(best, name, sizeof name);
        }
        if (sub) closedir(sub);
    }
    closedir(top);
    if (n && last) memcpy(last, best, sizeof best);
    return n;
}

#endif
