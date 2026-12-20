/* SPDX-License-Identifier: AGPL-3.0-or-later
 * Confirmation only. The caller owns the popup and checks the install type.
 */
#ifndef RAVEN_UNINSTALL_H
#define RAVEN_UNINSTALL_H
#include "tg_ui.h"

static int confirm_uninstall(tg_ui *ui)
{
    const tg_ui_item items[] = {
        { .label = "Cancel", .kind = TG_ITEM_LINK },
        { .label = "Uninstall Raven", .detail = "Saved channels and settings will be kept.",
          .kind = TG_ITEM_LINK },
    };
    int selected = 0, drawn = -1;
    int64_t end = mono_ms() + 30000;
    while (mono_ms() < end && !is_flying_armed() && !view_is_running()) {
        if (drawn != selected) {
            tg_ui_list(ui, "Uninstall Raven", "Are you sure you want to uninstall Raven?",
                       items, 2, selected, "OK select   BACK cancel");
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
