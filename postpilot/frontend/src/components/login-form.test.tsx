import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { LoginForm } from "./login-form";

function respond(...bodies: Array<[number, unknown]>) {
  const fn = vi.fn();
  for (const [status, body] of bodies) fn.mockResolvedValueOnce(new Response(JSON.stringify(body), { status }));
  vi.stubGlobal("fetch", fn);
  return fn;
}

describe("LoginForm", () => {
  it("logs in without 2FA", async () => {
    respond([200, { two_factor_required: false, two_factor_setup_required: true, csrf_token: "c" }]);
    const onDone = vi.fn();
    render(<LoginForm onDone={onDone} />);
    await userEvent.type(screen.getByLabelText("Email"), "a@b.co");
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(onDone).toHaveBeenCalledWith(expect.objectContaining({ two_factor_setup_required: true }));
  });

  it("asks for a code when 2FA is on", async () => {
    const f = respond(
      [200, { two_factor_required: true, challenge_token: "ch" }],
      [200, { two_factor_required: false, csrf_token: "c" }],
    );
    const onDone = vi.fn();
    render(<LoginForm onDone={onDone} />);
    await userEvent.type(screen.getByLabelText("Email"), "a@b.co");
    await userEvent.type(screen.getByLabelText("Password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await userEvent.type(await screen.findByLabelText(/6-digit code/), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Verify" }));
    expect(JSON.parse(f.mock.calls[1][1].body)).toEqual({ challenge_token: "ch", code: "123456" });
    expect(onDone).toHaveBeenCalled();
  });

  it("shows the server error", async () => {
    respond([401, { status: 401, code: "invalid_credentials", detail: "Wrong email or password" }]);
    render(<LoginForm onDone={vi.fn()} />);
    await userEvent.type(screen.getByLabelText("Email"), "a@b.co");
    await userEvent.type(screen.getByLabelText("Password"), "bad");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong email or password");
  });
});
