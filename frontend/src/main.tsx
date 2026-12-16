import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { initToken } from "./api/client";
import App from "./App";
import "./index.css";

initToken();
createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
