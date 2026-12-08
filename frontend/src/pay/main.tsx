import { createRoot } from "react-dom/client";
import "./pay.css";
import { PayPage } from "./PayPage";

const container = document.getElementById("root");
if (container) {
  createRoot(container).render(<PayPage />);
}
