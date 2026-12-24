# Automated Mixing & Filling Plant

A simulated syrup line built with Siemens S7-1500, WinCC, and Factory I/O. The Python companion reads PLC batch records over OPC UA, imports WinCC alarm and trend logs, and archives the results in SQLite. The local dashboard shows batch outcomes, alarms, and individual bottle fills.

## Demos

| Demo | What to watch |
| --- | --- |
| [Complete batch run](https://www.youtube.com/watch?v=fdzufK8NrRQ) | Recipe selection, dosing, mixing, heating, and filling. WinCC and the dashboard show the same completed batch with 33 accepted bottles and zero rejects. |
| [Fault handling](https://youtu.be/FtGjNoN3Wqk) | An out-of-tolerance bottle dose and a simulated water-valve feedback fault, followed by operator reset and recovery. |
| [Pause and resume](https://youtu.be/K7YcfSP3h9I) | How the PLC handles a pause during dosing, filling, or bottle positioning. |

The control project uses TIA Portal V20 and PLCSIM Advanced. The Python dashboard can also run on its own with sample data using the preview below.

## Try the dashboard offline

Install Python 3.14, then double-click **Preview_Dashboard.cmd** on Windows. It opens the dashboard in your browser using synthetic sample data. The preview works without Siemens software, additional Python packages, or network access. Keep the console open while browsing. Press Ctrl+C there to stop it.

You can also run `python outputs/preview_dashboard.py`. Select either of the two archived runs with PLC batch number 7 to see how the dashboard distinguishes them. Open the completed run's dose trend or the aborted run's alarm list. The sample database lives in a temporary folder, separate from any live batch history.

## Connect a live simulation on Windows

Run setup from the downloaded project folder in PowerShell. `python` should resolve to Python 3.14.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item plant.local.example.json plant.local.json
```

Open `plant.local.json` and set your simulator's OPC UA endpoint, WinCC log folder, and WinCC Runtime time zone. Relative paths in that file are relative to the file itself. The dashboard displays timestamps in Riyadh time. The configuration time zone tells the importer how to interpret WinCC log timestamps.

For live sync, you need the TIA Portal V20 project with WinCC, the S7-1500 in PLCSIM Advanced, and the matching Factory I/O scene. The live simulation files are separate from this Python source package. The PLC must expose the read-only `BatchHistoryRead` interface with `LastSavedSlot` and `Records`. Configure WinCC to write the `PlantAlarmLog*.csv`, `PlantContextLog*.csv`, and `PlantTrendLog*.csv` logs to the directory in `log_folder`.

Generate your own OPC UA client certificate and private key. The example below uses the paths in the supplied configuration.

```powershell
.\.venv\Scripts\python.exe .\outputs\opcua_batch_check.py --identity-dir .\local\opcua init-cert
```

Add `local/opcua/python-batch-reader.der` to the OPC UA server's trusted client list in TIA Portal. Export that server's public OPC UA certificate to `local/plc-server.cer`, or set `server_cert` to the exported path. The client uses Basic256Sha256 with Sign & Encrypt and a read-only PLC account. Use the `reader` account configured in the example or set `user` to your own read-only account.

Double-click **Launch_Plant.cmd**, select **Start live sync**, and enter the PLC reader password when prompted. Then choose **Open dashboard**. The collector polls every five seconds and stores live data in the configured SQLite database. Keep `plant.local.json`, the virtual environment, generated keys and certificates, and live data out of the repository.

## Source files

| File | Role |
| --- | --- |
| `outputs/opcua_batch_check.py` | Creates the local client identity and reads the PLC interface |
| `outputs/plant_collector.py` | Runs automatic OPC UA and WinCC sync |
| `outputs/wincc_history_import.py` | Parses WinCC CSVs and adds batch context to alarms and sampled values |
| `outputs/batch_history_store.py` and `plant_history.sql` | Define the SQLite archive and batch identity |
| `outputs/plant_dashboard.py`, `.html`, and `.js` | Serve and render the local dashboard |
| `outputs/plant_launcher.pyw` | Provides the Windows live-sync controls |
| `outputs/preview_dashboard.py` | Builds synthetic sample history and runs the offline preview |
