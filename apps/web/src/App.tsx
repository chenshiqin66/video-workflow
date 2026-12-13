import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Home } from "./pages/Home";
import { Studio } from "./pages/Studio";

export function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/p/:projectId" element={<Studio />} />
      </Routes>
    </BrowserRouter>
  );
}
