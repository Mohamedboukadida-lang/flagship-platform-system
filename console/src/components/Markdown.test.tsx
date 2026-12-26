import { render } from "@testing-library/react";
import { describe, expect, test } from "vitest";

import { Markdown } from "./Markdown";

const html = (text: string) => render(<p><Markdown text={text} /></p>).container.innerHTML;

describe("Markdown", () => {
  test("renders inline code, bold and italic", () => {
    expect(html("Use `make up`, **then** wait *a* _moment_.")).toBe(
      "<p>Use <code>make up</code>, <strong>then</strong> wait <em>a</em> <em>moment</em>.</p>",
    );
  });

  test("HTML from the model is text, never markup", () => {
    const text = '<img src=x onerror="alert(1)"><script>alert(2)</script>';
    const { container } = render(<p><Markdown text={text} /></p>);
    expect(container.querySelector("img, script")).toBeNull();
    expect(container.textContent).toBe(text);
  });

  test("links stay text: the model's URLs are not made clickable", () => {
    const { container } = render(<p><Markdown text="See [the form](https://evil.test) or https://evil.test" /></p>);
    expect(container.querySelector("a")).toBeNull();
  });

  test("markers without a pair, and arithmetic, stay as written", () => {
    expect(html("2 * 3 * 4 and a lone ` and snake_case_name")).toBe("<p>2 * 3 * 4 and a lone ` and snake_case_name</p>");
    expect(html("x_y_ but _z_")).toBe("<p>x_y_ but <em>z</em></p>");
  });
});
