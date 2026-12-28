import { useSearchParams } from "react-router";

import { FAILURE_CODES, PURPOSES, readFilters } from "../hooks";
import { MEANINGS } from "../failures";

/** The filters live in the address, so a filtered list can be shared and survives reload. */
export function TraceFilters() {
  const [params, setParams] = useSearchParams();
  const filters = readFilters(params);
  const set = (name: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value);
    else next.delete(name);
    setParams(next);
  };
  return (
    <form className="filters" aria-label="Filter traces" onSubmit={(event) => { event.preventDefault(); }}>
      <label>
        Failure{" "}
        <select value={filters.failure ?? ""} onChange={(event) => { set("failure", event.target.value); }}>
          <option value="">Any</option>
          {FAILURE_CODES.map((code) => (
            <option key={code} value={code}>
              {code}: {MEANINGS[code]}
            </option>
          ))}
        </select>
      </label>
      <label>
        Model call{" "}
        <select value={filters.purpose ?? ""} onChange={(event) => { set("purpose", event.target.value); }}>
          <option value="">Any</option>
          {PURPOSES.map((purpose) => (
            <option key={purpose} value={purpose}>
              {purpose}
            </option>
          ))}
        </select>
      </label>
      <label>
        From{" "}
        <input type="date" value={filters.from ?? ""} onChange={(event) => { set("from", event.target.value); }} />
      </label>
      <label>
        To{" "}
        <input type="date" value={filters.to ?? ""} onChange={(event) => { set("to", event.target.value); }} />
      </label>
    </form>
  );
}
