/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Confirmation only. The caller owns the popup and checks the install type. Drawn in the
 * Raven look (raven_draw_uninstall, the mod's ui/raven_ui.c), not the runtime's own screens.
 */
#ifndef RAVEN_UNINSTALL_H
#define RAVEN_UNINSTALL_H
#include "tg_ui.h"

void raven_draw_uninstall(tg_ui *ui, int selected);

static int confirm_uninstall(tg_ui *ui)
{
    int selected = 0, drawn = -1;
    int64_t end = mono_ms() + 30000;
    while (mono_ms() < end && !is_flying_armed() && !view_is_running()) {
        if (drawn != selected) {
            raven_draw_uninstall(ui, selected);
            if (tg_ui_present(ui) != 0) return 0;
            drawn = selected;
        }
        switch (tg_ui_key(ui, 100)) {
        case TG_UI_UP: case TG_UI_LEFT: selected = 0; break;
        case TG_UI_DOWN: case TG_UI_RIGHT: selected = 1; break;
        case TG_UI_BACK: case TG_UI_EXIT: return 0;
        case TG_UI_OK:
            return drawn == 1 && mono_ms() < end && !is_flying_armed() && !view_is_running();
        }
    }
    return 0;
}

#endif
