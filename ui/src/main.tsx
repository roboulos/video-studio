import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import "./index.css"
import "./app/studio.css"
import { Root } from "./app/Root"

createRoot(document.getElementById("app")!).render(<StrictMode><Root /></StrictMode>)
