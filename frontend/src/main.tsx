import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { MotionConfig } from "framer-motion";
import "./index.css";
import "./workspace.css";

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <MotionConfig reducedMotion="user"><App /></MotionConfig>
  </StrictMode>
);
