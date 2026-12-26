import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { createUserManager } from "./auth/userManager";
import { loadConfig } from "./config";
import "./styles.css";

const root = document.getElementById("root");
if (!root) throw new Error("index.html has no #root element");

const config = loadConfig();
const manager = createUserManager(config);

createRoot(root).render(
  <StrictMode>
    <App manager={manager} config={config} />
  </StrictMode>,
);
