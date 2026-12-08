import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Home } from "./pages/Home";
import { Wizard } from "./pages/Wizard";

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/p/:projectId" element={<Wizard />} />
      </Routes>
    </BrowserRouter>
  );
}
