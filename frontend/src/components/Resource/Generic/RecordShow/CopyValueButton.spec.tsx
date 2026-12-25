import { AdminContext } from "react-admin";

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import polyglotI18nProvider from "ra-i18n-polyglot";
import { beforeEach, describe, expect, it, vi } from "vitest";

import en from "../../../../i18n/en";
import CopyValueButton, { useCopyToClipboard } from "./CopyValueButton";

import "@testing-library/jest-dom/vitest";

/**
 * The copy action of one value: what is offered, what lands on the clipboard
 * and what the user hears when the clipboard refuses.
 */

const notify = vi.hoisted(() => vi.fn());
vi.mock("react-admin", async () => ({
  ...(await vi.importActual<typeof import("react-admin")>("react-admin")),
  useNotify: () => notify,
}));

const writeText = vi.fn();

const renderButton = (props: { value?: string | null; tooltipKey?: string }) =>
  render(
    <AdminContext i18nProvider={polyglotI18nProvider(() => en, "en")}>
      <CopyValueButton
        value={props.value}
        tooltipKey={props.tooltipKey ?? "recordShow.copyId"}
      />
    </AdminContext>,
  );

beforeEach(() => {
  notify.mockClear();
  writeText.mockReset();
  writeText.mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
});

describe("CopyValueButton", () => {
  it("offers the value under the name of the value it copies", () => {
    renderButton({ value: "1e2a", tooltipKey: "recordShow.copyIdentifier" });
    expect(
      screen.getByRole("button", { name: "Copy resource identifier" }),
    ).toBeInTheDocument();
  });

  it("offers nothing for a value the api did not answer", () => {
    renderButton({ value: undefined });
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
    renderButton({ value: "" });
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("puts the whole value on the clipboard when it is clicked", async () => {
    renderButton({ value: "b2a0ba52-2d34-4e11-a79b-8b3edf9f7f4b" });
    fireEvent.click(screen.getByRole("button", { name: "Copy UUID" }));
    expect(writeText).toHaveBeenCalledWith(
      "b2a0ba52-2d34-4e11-a79b-8b3edf9f7f4b",
    );
    await waitFor(() =>
      expect(notify).toHaveBeenCalledWith("recordShow.copied", { type: "info" }),
    );
  });

  it("says when the clipboard refuses instead of promising a copy", async () => {
    writeText.mockRejectedValue(new Error("not focused"));
    renderButton({ value: "b2a0ba52" });
    fireEvent.click(screen.getByRole("button", { name: "Copy UUID" }));
    await waitFor(() =>
      expect(notify).toHaveBeenCalledWith("recordShow.copyFailed", {
        type: "warning",
      }),
    );
  });
});

describe("useCopyToClipboard", () => {
  /** the hook of the header of a show screen, which copies without a button */
  const Copier = ({ value }: { value: string }) => {
    const copy = useCopyToClipboard();
    return <button type="button" onClick={() => void copy(value)}>copy</button>;
  };

  it("reads as the button reads, because it is the same rule", async () => {
    render(
      <AdminContext i18nProvider={polyglotI18nProvider(() => en, "en")}>
        <Copier value="d41d8cd9" />
      </AdminContext>,
    );
    fireEvent.click(screen.getByRole("button", { name: "copy" }));
    expect(writeText).toHaveBeenCalledWith("d41d8cd9");
    await waitFor(() =>
      expect(notify).toHaveBeenCalledWith("recordShow.copied", { type: "info" }),
    );
  });
});
