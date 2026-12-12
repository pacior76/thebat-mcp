"""Lokalny podgląd jednej odpowiedzi. Zamknięcie, Escape lub brak decyzji anulują wysyłkę."""

import json
import sys
import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText


def main() -> None:
    data = json.load(sys.stdin)
    root = tk.Tk()
    root.title("The Bat! MCP — potwierdź odpowiedź")
    root.geometry("720x540")
    root.minsize(480, 360)
    root.columnconfigure(0, weight=1)
    root.rowconfigure(2, weight=1)
    ttk.Label(root, text="Czy wysłać tę odpowiedź?", font=("Segoe UI", 15, "bold")).grid(
        row=0, sticky="w", padx=18, pady=(14, 5))
    info = f"Konto: {data['account']}\nDo: {data['recipient']}"
    if data["different_reply_to"]:
        info += f"\nUwaga! Adres odpowiedzi różni się od nadawcy ({data['original_sender']})."
    if not data["thread_header"]:
        info += "\nBrak Message-ID. Odpowiedź może pojawić się w osobnym wątku."
    ttk.Label(root, text=info, wraplength=650, font=("Segoe UI", 11)).grid(
        row=1, sticky="ew", padx=18, pady=5)
    view = ScrolledText(root, wrap="word", font=("Segoe UI", 11), padx=12, pady=10)
    view.insert("1.0", f"Temat: {data['subject']}\n\n{data['body']}")
    view.configure(state="disabled")
    view.grid(row=2, sticky="nsew", padx=18, pady=8)
    bar = ttk.Frame(root)
    bar.grid(row=3, sticky="ew", padx=18, pady=(4, 16))
    ttk.Label(bar, text="Bez decyzji okno zamknie się po 80 s.").pack(side="left")

    def approve():
        print("CONFIRMED", flush=True)
        root.destroy()

    ttk.Button(bar, text="Wyślij odpowiedź", command=approve).pack(side="right")
    cancel = ttk.Button(bar, text="Anuluj", command=root.destroy)
    cancel.pack(side="right", padx=10)
    cancel.focus_set()
    root.bind("<Escape>", lambda event: root.destroy())
    root.after(80000, root.destroy)
    root.attributes("-topmost", True)
    root.mainloop()


if __name__ == "__main__":
    main()
