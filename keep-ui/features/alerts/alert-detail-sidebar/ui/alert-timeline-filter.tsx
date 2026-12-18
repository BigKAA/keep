import React from "react";
import { Menu, MenuButton, MenuItem, MenuItems } from "@headlessui/react";
import clsx from "clsx";
import {
  AdjustmentsHorizontalIcon,
  ArrowUturnLeftIcon,
  CheckIcon,
} from "@heroicons/react/24/outline";
import { EnabledGroups, GROUPS } from "../lib/timeline-groups";
import "@/shared/ui/DropdownMenu/DropdownMenu.css";

// Why Headless UI Menu and not the shared DropdownMenu: the alert detail
// sidebar is a Headless UI Dialog whose panel is portaled into
// #headlessui-portal-root (z-index 55, see app/globals.css). DropdownMenu
// portals to a plain div under body, so inside the sidebar its menu is
// painted behind the dialog panel and cannot be clicked. MenuItems renders
// into the same #headlessui-portal-root, above the sidebar panel.
// The root must render an element: with Sentry's prop instrumentation a
// prop-less Menu renders a Fragment and crashes the page (Headless UI
// cannot forward the data-* props onto a Fragment).

// Headless UI 2.2.0 MenuItem hard-codes role="menuitem" in the props it
// merges onto the rendered element, and its mergeProps lets those library
// props overwrite a role passed from the outside. The checkbox semantics
// are therefore applied through a ref callback, which runs after React has
// committed the library's role attribute, so role="menuitemcheckbox" wins
// without a re-render fight (aria-checked, in contrast, is forwarded
// untouched by the library).
const setCheckboxItemRole = (element: HTMLElement | null) => {
  if (element) {
    element.setAttribute("role", "menuitemcheckbox");
  }
};

type AlertTimelineFilterProps = {
  groups: EnabledGroups;
  onChange: (groups: EnabledGroups) => void;
  onReset: () => void;
};

export const AlertTimelineFilter: React.FC<AlertTimelineFilterProps> = ({
  groups,
  onChange,
  onReset,
}) => {
  const handleToggle = (groupId: string) => {
    onChange({ ...groups, [groupId]: !groups[groupId] });
  };

  const itemClassName = (focused: boolean) =>
    clsx("DropdownMenuItem", focused && "bg-slate-100");

  return (
    <Menu as="div" className="flex items-center">
      <MenuButton
        title="Filter events"
        aria-label="Filter events"
        className="DropdownMenuButton group text-gray-500 group-hover:text-orange-500"
      >
        <AdjustmentsHorizontalIcon className="w-4 h-4 text-gray-500 group-hover:text-orange-500" />
      </MenuButton>
      <MenuItems anchor="bottom end" className="DropdownMenu">
        {GROUPS.map((group) => (
          <MenuItem key={group.id}>
            {({ focus }) => (
              // The menuitemcheckbox role is applied imperatively through
              // the ref below because Headless UI overwrites a role prop;
              // the lint rule cannot see that role, hence the suppression.
              // eslint-disable-next-line jsx-a11y/role-supports-aria-props
              <button
                type="button"
                className={itemClassName(focus)}
                aria-checked={Boolean(groups[group.id])}
                ref={setCheckboxItemRole}
                onClick={(event) => {
                  // Headless UI closes the menu from its own click handler
                  // and skips the remaining handlers in the chain once
                  // defaultPrevented is set, so preventing the default here
                  // keeps the menu open while groups are toggled.
                  event.preventDefault();
                  handleToggle(group.id);
                }}
                onKeyDown={(event) => {
                  // The MenuItems keydown handler closes the menu on Enter
                  // and Space and then clicks the focused item. Swallow both
                  // keys here so the menu stays open and the toggle runs
                  // exactly once; Escape, the arrow keys and Tab keep their
                  // default menu handling.
                  if (event.key === "Enter" || event.key === " ") {
                    event.preventDefault();
                    event.stopPropagation();
                    handleToggle(group.id);
                  }
                }}
              >
                {groups[group.id] && (
                  <CheckIcon
                    className="w-4 h-4"
                    data-testid="icon-check"
                    aria-hidden="true"
                  />
                )}
                {group.label}
              </button>
            )}
          </MenuItem>
        ))}
        <MenuItem>
          {({ focus }) => (
            <button
              type="button"
              className={itemClassName(focus)}
              onClick={onReset}
            >
              <ArrowUturnLeftIcon className="w-4 h-4" aria-hidden="true" />
              Reset to default
            </button>
          )}
        </MenuItem>
      </MenuItems>
    </Menu>
  );
};
