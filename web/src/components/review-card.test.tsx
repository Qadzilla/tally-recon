import { act, createRef } from "react";

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Match } from "@/lib/api";

import { ReviewCard, type ReviewCardHandle } from "./review-card";

const MATCH: Match = {
  id: "m_5d98837fff7c5edd",
  source: "bills",
  shape: "one_to_one",
  tier: "fuzzy",
  confidence_bps: 7950,
  bank_ids: ["019f2000-0000-7000-8000-000000001182"],
  record_ids: ["bills:B-00006"],
  currency: "USD",
  bank_amount: -600000,
  record_amount: -598430,
  amount_difference: -1570,
  date_difference_days: 0,
  vendor_similarity: 100,
  reference_match: false,
  explanation: ["amounts differ by -$15.70 (0.26% of the bank amount)", "same date"],
  status: "needs_review",
  review_reasons: ["amounts differ by -$15.70; the default amount rule allows $0.00"],
  resolved: {},
};

describe("ReviewCard", () => {
  it("shows the figures and the reasons for review", () => {
    render(<ReviewCard match={MATCH} readOnly={false} busy={false} onDecide={() => {}} />);
    expect(screen.getByText("-$6,000.00")).toBeTruthy();
    expect(screen.getByText("confidence 79.5%")).toBeTruthy();
    expect(screen.getByText(MATCH.review_reasons![0]!)).toBeTruthy();
    expect(screen.getByText("same date")).toBeTruthy();
  });

  it("sends the verdict with the note", () => {
    const onDecide = vi.fn();
    render(<ReviewCard match={MATCH} readOnly={false} busy={false} onDecide={onDecide} />);
    fireEvent.change(screen.getByLabelText(`Note for ${MATCH.id}`), { target: { value: "invoice checked" } });
    fireEvent.click(screen.getByText("Accept"));
    fireEvent.click(screen.getByText("Reject"));
    expect(onDecide.mock.calls).toEqual([["accept", "invoice checked"], ["reject", "invoice checked"]]);
  });

  it("disables decisions when read-only", () => {
    render(<ReviewCard match={MATCH} readOnly busy={false} onDecide={() => {}} />);
    expect((screen.getByText("Accept") as HTMLButtonElement).disabled).toBe(true);
    expect((screen.getByText("Reject") as HTMLButtonElement).disabled).toBe(true);
  });

  it("decides from the keyboard handle with the typed note", () => {
    const onDecide = vi.fn();
    const ref = createRef<ReviewCardHandle>();
    render(<ReviewCard ref={ref} match={MATCH} readOnly={false} busy={false} onDecide={onDecide} />);
    act(() => ref.current!.focusNote());
    const note = screen.getByLabelText(`Note for ${MATCH.id}`);
    expect(document.activeElement).toBe(note);
    fireEvent.change(note, { target: { value: "by keyboard" } });
    fireEvent.keyDown(note, { key: "Escape" });
    expect(document.activeElement).not.toBe(note);
    act(() => ref.current!.decide("reject"));
    expect(onDecide.mock.calls).toEqual([["reject", "by keyboard"]]);
  });

  it("ignores keyboard decisions when read-only or busy", () => {
    const onDecide = vi.fn();
    const ref = createRef<ReviewCardHandle>();
    const { rerender } = render(<ReviewCard ref={ref} match={MATCH} readOnly busy={false} onDecide={onDecide} />);
    act(() => ref.current!.decide("accept"));
    rerender(<ReviewCard ref={ref} match={MATCH} readOnly={false} busy onDecide={onDecide} />);
    act(() => ref.current!.decide("accept"));
    expect(onDecide).not.toHaveBeenCalled();
  });

  it("marks the selected card", () => {
    render(<ReviewCard match={MATCH} readOnly={false} busy={false} onDecide={() => {}} selected />);
    expect(screen.getByTestId("review-item").getAttribute("aria-current")).toBe("true");
  });
});
