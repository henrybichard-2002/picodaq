# -*- coding: utf-8 -*-
"""
Created on Tue Nov  3 16:19:40 2026

@author: HenryBichard
"""

import tkinter as tk
from tkinter import ttk, messagebox
import ctypes

class CAENHVController(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("CAEN N14xxET HV Dashboard")
        self.geometry("450x350")
        self.handle = ctypes.c_int(-1)
        self.is_connected = False
        
        # Load DLL
        try:
            self.caen = ctypes.cdll.LoadLibrary("CAENHVWrapper.dll")
        except OSError:
            messagebox.showerror("DLL Error", "Could not find CAENHVWrapper.dll.")
            self.destroy()
            return
            
        self.create_widgets()
        self.poll_monitor()

    def create_widgets(self):
        # --- Connection Frame ---
        conn_frame = ttk.LabelFrame(self, text="Connection (NDT14xx)")
        conn_frame.pack(padx=10, pady=10, fill="x")
        
        ttk.Label(conn_frame, text="IP Address:").grid(row=0, column=0, padx=5, pady=5)
        self.ip_entry = ttk.Entry(conn_frame, width=15)
        self.ip_entry.insert(0, "169.254.89.100")
        self.ip_entry.grid(row=0, column=1, padx=5, pady=5)
        
        self.connect_btn = ttk.Button(conn_frame, text="Connect", command=self.toggle_connection)
        self.connect_btn.grid(row=0, column=2, padx=5, pady=5)
        
        self.status_lbl = ttk.Label(conn_frame, text="Disconnected", foreground="red")
        self.status_lbl.grid(row=0, column=3, padx=5, pady=5)

        # --- Control Frame ---
        ctrl_frame = ttk.LabelFrame(self, text="Channel 0 Controls")
        ctrl_frame.pack(padx=10, pady=10, fill="x")
        
        ttk.Label(ctrl_frame, text="Target Voltage (V):").grid(row=0, column=0, padx=5, pady=5, sticky="e")
        self.vset_entry = ttk.Entry(ctrl_frame, width=10)
        self.vset_entry.insert(0, "100.0")
        self.vset_entry.grid(row=0, column=1, padx=5, pady=5)
        
        ttk.Label(ctrl_frame, text="Current Limit (uA):").grid(row=1, column=0, padx=5, pady=5, sticky="e")
        self.iset_entry = ttk.Entry(ctrl_frame, width=10)
        self.iset_entry.insert(0, "10.0")
        self.iset_entry.grid(row=1, column=1, padx=5, pady=5)
        
        ttk.Button(ctrl_frame, text="Apply Limits", command=self.apply_limits).grid(row=0, column=2, rowspan=2, padx=10)
        
        self.power_var = tk.IntVar()
        self.power_btn = ttk.Checkbutton(ctrl_frame, text="Channel ON", variable=self.power_var, command=self.toggle_power, style="Switch.TCheckbutton")
        self.power_btn.grid(row=2, column=0, columnspan=3, pady=10)
        self.power_btn.state(['disabled'])

        # --- Monitor Frame ---
        mon_frame = ttk.LabelFrame(self, text="Live Readings (Ch 0)")
        mon_frame.pack(padx=10, pady=10, fill="x")
        
        ttk.Label(mon_frame, text="VMON:", font=("Arial", 12, "bold")).grid(row=0, column=0, padx=20, pady=5)
        self.vmon_lbl = ttk.Label(mon_frame, text="0.00 V", font=("Arial", 12))
        self.vmon_lbl.grid(row=0, column=1, padx=20, pady=5)
        
        ttk.Label(mon_frame, text="IMON:", font=("Arial", 12, "bold")).grid(row=1, column=0, padx=20, pady=5)
        self.imon_lbl = ttk.Label(mon_frame, text="0.00 uA", font=("Arial", 12))
        self.imon_lbl.grid(row=1, column=1, padx=20, pady=5)

    def toggle_connection(self):
        if not self.is_connected:
            ip = self.ip_entry.get().encode('utf-8')
            res = self.caen.CAENHV_InitSystem(ctypes.c_int(11), ctypes.c_int(0), ip, b"admin", b"admin", ctypes.byref(self.handle))
            
            if res == 0:
                self.is_connected = True
                self.connect_btn.config(text="Disconnect")
                self.status_lbl.config(text="Connected", foreground="green")
                self.power_btn.state(['!disabled'])
            else:
                messagebox.showerror("Connection Error", f"Failed to connect. Error code: {res}")
        else:
            self.caen.CAENHV_DeinitSystem(self.handle)
            self.is_connected = False
            self.connect_btn.config(text="Connect")
            self.status_lbl.config(text="Disconnected", foreground="red")
            self.power_btn.state(['disabled'])
            self.power_var.set(0)

    def apply_limits(self):
        if not self.is_connected: return
        try:
            vset = ctypes.c_float(float(self.vset_entry.get()))
            iset = ctypes.c_float(float(self.iset_entry.get()))
            ch_list = (ctypes.c_ushort * 1)(0) # Channel 0
            
            # Set V0Set
            self.caen.CAENHV_SetChParam(self.handle, 0, b"V0Set", 1, ch_list, ctypes.byref(vset))
            # Set I0Set
            self.caen.CAENHV_SetChParam(self.handle, 0, b"I0Set", 1, ch_list, ctypes.byref(iset))
        except ValueError:
            messagebox.showwarning("Input Error", "Please enter valid numbers.")

    def toggle_power(self):
        if not self.is_connected: return
        state = ctypes.c_int(self.power_var.get())
        ch_list = (ctypes.c_ushort * 1)(0)
        self.caen.CAENHV_SetChParam(self.handle, 0, b"Pw", 1, ch_list, ctypes.byref(state))

    def poll_monitor(self):
        if self.is_connected:
            vmon_val = (ctypes.c_float * 1)()
            imon_val = (ctypes.c_float * 1)()
            ch_list = (ctypes.c_ushort * 1)(0)
            
            # Read VMon
            self.caen.CAENHV_GetChParam(self.handle, 0, b"VMon", 1, ch_list, vmon_val)
            # Read IMon
            self.caen.CAENHV_GetChParam(self.handle, 0, b"IMon", 1, ch_list, imon_val)
            
            self.vmon_lbl.config(text=f"{vmon_val[0]:.2f} V")
            self.imon_lbl.config(text=f"{imon_val[0]:.3f} uA")
            
        # Schedule the next poll in 1000 ms (1 second)
        self.after(1000, self.poll_monitor)

if __name__ == "__main__":
    app = CAENHVController()
    app.mainloop()