import React from "react";
import { render, screen, fireEvent } from "@testing-library/react";
import { AlertTimelineFilter } from "../alert-timeline-filter";
import {
  DEFAULT_ENABLED_GROUPS,
  EnabledGroups,
  GROUPS,
} from "../../lib/timeline-groups";

// Give the icons stable test ids so the checked state of menu items can be
// asserted without depending on the actual SVG output.
jest.mock("@heroicons/react/24/outline", () => ({
  AdjustmentsHorizontalIcon: () => <span data-testid="icon-trigger" />,
  CheckIcon: () => <span data-testid="icon-check" />,
  ArrowUturnLeftIcon: () => <span data-testid="icon-reset" />,
}));

const openMenu = () => {
  // The Headless UI MenuButton toggle listens to click.
  fireEvent.click(screen.getByRole("button", { name: "Filter events" }));
};

describe("AlertTimelineFilter", () => {
  it("exposes the trigger under the accessible name 'Filter events'", () => {
    render(
      <AlertTimelineFilter
        groups={DEFAULT_ENABLED_GROUPS}
        onChange={jest.fn()}
        onReset={jest.fn()}
      />
    );

    const trigger = screen.getByRole("button", { name: "Filter events" });
    expect(trigger).toBeInTheDocument();
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
  });

  it("renders six groups with the enabled ones checked", () => {
    render(
      <AlertTimelineFilter
        groups={DEFAULT_ENABLED_GROUPS}
        onChange={jest.fn()}
        onReset={jest.fn()}
      />
    );

    openMenu();

    for (const group of GROUPS) {
      expect(screen.getByText(group.label)).toBeInTheDocument();
    }

    expect(screen.getByText("Reset to default")).toBeInTheDocument();

    // Only the default group is enabled, so exactly one check icon.
    const checkIcons = screen.getAllByTestId("icon-check");
    expect(checkIcons).toHaveLength(1);
    expect(
      screen.getByText("Firing and resolved").closest("button")
    ).toContainElement(checkIcons[0]);
    expect(
      screen.getByText("Other status changes").closest("button")
    ).not.toContainElement(checkIcons[0]);
  });

  it("renders the menu inside the Headless UI portal root above the sidebar", () => {
    render(
      <AlertTimelineFilter
        groups={DEFAULT_ENABLED_GROUPS}
        onChange={jest.fn()}
        onReset={jest.fn()}
      />
    );

    openMenu();

    // The shared DropdownMenu portals under body and loses the z-index race
    // against the sidebar Headless UI Dialog. Headless UI renders this menu
    // into #headlessui-portal-root, whose z-index 55 in app/globals.css is
    // what stacks it above the sidebar panel; this assertion guards against
    // reintroducing a menu that lands outside that root.
    expect(
      screen.getByRole("menu").closest("#headlessui-portal-root")
    ).not.toBeNull();
  });

  it("toggles a disabled group through onChange and closes the menu", () => {
    const onChange = jest.fn();
    render(
      <AlertTimelineFilter
        groups={DEFAULT_ENABLED_GROUPS}
        onChange={onChange}
        onReset={jest.fn()}
      />
    );

    openMenu();
    fireEvent.click(screen.getByText("Comments"));

    expect(onChange).toHaveBeenCalledTimes(1);
    expect(onChange).toHaveBeenCalledWith({
      ...DEFAULT_ENABLED_GROUPS,
      comments: true,
    });
    // Clicking an item closes the Headless UI menu.
    expect(screen.queryByRole("menu")).not.toBeInTheDocument();
    expect(screen.queryByText("Comments")).not.toBeInTheDocument();
  });

  it("toggles an enabled group off through onChange", () => {
    const onChange = jest.fn();
    const groups: EnabledGroups = { ...DEFAULT_ENABLED_GROUPS };
    render(
      <AlertTimelineFilter
        groups={groups}
        onChange={onChange}
        onReset={jest.fn()}
      />
    );

    openMenu();
    fireEvent.click(screen.getByText("Firing and resolved"));

    expect(onChange).toHaveBeenCalledWith({
      ...DEFAULT_ENABLED_GROUPS,
      transitions: false,
    });
  });

  it("resets to the default groups through onReset", () => {
    const onReset = jest.fn();
    render(
      <AlertTimelineFilter
        groups={{ ...DEFAULT_ENABLED_GROUPS, comments: true }}
        onChange={jest.fn()}
        onReset={onReset}
      />
    );

    openMenu();
    fireEvent.click(screen.getByText("Reset to default"));

    expect(onReset).toHaveBeenCalledTimes(1);
  });
});
