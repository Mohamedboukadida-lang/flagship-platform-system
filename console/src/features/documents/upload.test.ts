import { describe, expect, test } from "vitest";

import { ApiError } from "../../api/client";
import { mimeOf, sha256Base64, titleOf, uploadError, UploadRejected } from "./upload";

describe("upload helpers", () => {
  test("hashes like S3's checksum header: base64 of the SHA-256", async () => {
    // Known values: FIPS 180-2's "abc" vector, and one computed with Python's hashlib.
    const encode = (text: string) => new TextEncoder().encode(text).buffer;
    expect(await sha256Base64(encode("abc"))).toBe("ungWv48Bz+pBQUDeXa4iI7ADYaOWF3qctBD/YfIAFa0=");
    expect(await sha256Base64(encode("Staff accrue two days of leave per month."))).toBe("zRjSrTq4vuFAF1OJUTPBFJTv0PMsf0ASP/u9S/Lt0i0=");
  });

  test.each([
    ["policy.pdf", "application/pdf", "application/pdf"],
    ["notes.md", "", "text/markdown"],
    ["notes.markdown", "text/x-markdown", "text/markdown"],
    ["readme.txt", "text/plain", "text/plain"],
    ["README.TXT", "", "text/plain"],
  ])("%s (%s) is sent as %s", (name, type, mime) => {
    expect(mimeOf(new File(["x"], name, { type }))).toBe(mime);
  });

  test.each([
    ["page.html", "text/html"],
    ["sheet.xlsx", ""],
    ["noextension", ""],
  ])("%s (%s) is refused", (name, type) => {
    expect(() => mimeOf(new File(["x"], name, { type }))).toThrow(UploadRejected);
  });

  test("the title is the file name without its extension", () => {
    expect(titleOf("Leave policy 2026.pdf")).toBe("Leave policy 2026");
    expect(titleOf(".env")).toBe(".env");
    expect(titleOf("x".repeat(400) + ".md")).toHaveLength(300);
  });

  test("errors read as sentences for the user", () => {
    expect(uploadError(new ApiError(403, null))).toBe("You can read this collection but not add to it.");
    expect(
      uploadError(
        new ApiError(409, { type: "", title: "Conflict", status: 409, detail: "ingestion failed; register the file again", code: "conflict", trace_id: null }),
      ),
    ).toBe("Ingestion failed; register the file again.");
    expect(uploadError(new TypeError("Failed to fetch"))).toMatch(/could not be sent/);
  });
});
