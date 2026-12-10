import tkinter as tk

root = tk.Tk()
root.title("GIGAAM_PASTE_TEST")
text = tk.Text(root, width=80, height=8)
text.pack()


def dump() -> None:
    print("CONTENT:", repr(text.get("1.0", "end-1c")), flush=True)
    root.destroy()


root.after(7000, dump)
root.after(300, lambda: (root.focus_force(), text.focus_force()))
root.mainloop()
