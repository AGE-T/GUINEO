// GUINEO.exe - starts GUINEO without a console window.
//
// Does what launch.bat does: finds Python 3.11 and runs bootstrap.py, which
// checks (on the first start: installs) everything and opens the app. The
// output goes to a small window instead of a console. Python, the packages
// and the models are not inside this file.
//
// Build: python tools/launcher/build.py   (C# 5, the compiler in Windows)

using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

static class Program
{
    const string PythonUrl =
        "https://www.python.org/downloads/release/python-3119/";

    [STAThread]
    static int Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        string root = AppDomain.CurrentDomain.BaseDirectory;

        // A double double-click must not run two installations at once.
        bool first;
        using (new Mutex(true, "GUINEO_launcher_" +
               root.ToLowerInvariant().Replace('\\', '/'), out first))
        {
            if (!first) return 0;
            if (!File.Exists(Path.Combine(root, "bootstrap.py")))
            {
                Error("GUINEO.exe must stay in the GUINEO folder, next to " +
                      "bootstrap.py.\n\nFor the desktop, right-click it and " +
                      "create a shortcut.");
                return 1;
            }
            var window = new StartWindow(root);
            Application.Run(window);
            if (window.PythonMissing)
            {
                if (MessageBox.Show(
                        "GUINEO needs Python 3.11, which was not found on " +
                        "this computer.\n\nInstall it with \"Add Python to " +
                        "PATH\" ticked, then start GUINEO again.\n\nOpen " +
                        "the download page now?", "GUINEO",
                        MessageBoxButtons.YesNo, MessageBoxIcon.Warning)
                    == DialogResult.Yes)
                    Process.Start(PythonUrl);
            }
            return window.Result;
        }
    }

    public static void Error(string text)
    {
        MessageBox.Show(text, "GUINEO", MessageBoxButtons.OK,
                        MessageBoxIcon.Error);
    }
}

class StartWindow : Form
{
    public bool PythonMissing;
    public int Result = 1;

    readonly string root;
    readonly Label status = new Label();
    readonly LinkLabel details = new LinkLabel();
    readonly LinkLabel openLog = new LinkLabel();
    readonly ProgressBar bar = new ProgressBar();
    readonly TextBox log = new TextBox();
    readonly System.Windows.Forms.Timer appTimer =
        new System.Windows.Forms.Timer();
    readonly Stopwatch waited = new Stopwatch();
    HashSet<int> windowsBefore;
    Process bootstrap;
    volatile bool launched;       // the app is running: nothing to cancel
    volatile bool closing;
    bool failed;

    public StartWindow(string root)
    {
        this.root = root;
        Text = "GUINEO";
        Font = new Font("Segoe UI", 9f);
        AutoScaleDimensions = new SizeF(96f, 96f);
        AutoScaleMode = AutoScaleMode.Dpi;
        ClientSize = new Size(460, 116);
        FormBorderStyle = FormBorderStyle.FixedSingle;
        MaximizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(24, 24, 27);
        ForeColor = Color.FromArgb(235, 235, 240);
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); }
        catch (Exception) { }

        var logo = new PictureBox();
        logo.SetBounds(16, 16, 84, 84);
        logo.SizeMode = PictureBoxSizeMode.Zoom;
        Stream png = Assembly.GetExecutingAssembly()
            .GetManifestResourceStream("logo.png");
        if (png != null) logo.Image = Image.FromStream(png);

        status.SetBounds(116, 18, 328, 36);
        status.AutoEllipsis = true;
        status.Text = "Starting...";
        bar.SetBounds(116, 60, 328, 8);
        bar.Style = ProgressBarStyle.Marquee;
        details.SetBounds(113, 78, 100, 20);
        details.Text = "Show details";
        details.LinkColor = details.ActiveLinkColor =
            openLog.LinkColor = openLog.ActiveLinkColor =
            Color.FromArgb(205, 110, 205);
        details.LinkClicked += delegate { ShowDetails(!log.Visible); };
        openLog.SetBounds(344, 78, 100, 20);
        openLog.TextAlign = ContentAlignment.TopRight;
        openLog.Text = "Open log file";
        openLog.Visible = false;
        openLog.LinkClicked += delegate
        {
            string file = Path.Combine(root, "logs", "bootstrap.log");
            if (File.Exists(file)) Process.Start("notepad.exe",
                                                 "\"" + file + "\"");
        };
        log.SetBounds(16, 112, 428, 210);
        log.Multiline = log.ReadOnly = true;
        log.ScrollBars = ScrollBars.Vertical;
        log.BackColor = Color.FromArgb(14, 14, 16);
        log.ForeColor = Color.FromArgb(190, 190, 200);
        log.BorderStyle = BorderStyle.FixedSingle;
        log.Font = new Font("Consolas", 8.5f);
        log.Visible = false;
        Controls.AddRange(new Control[]
            { logo, status, bar, details, openLog, log });

        appTimer.Interval = 250;
        appTimer.Tick += delegate { WaitForApp(); };
        Shown += delegate
        {
            var thread = new Thread(Run);
            thread.IsBackground = true;
            thread.Start();
        };
        FormClosing += OnClosing;
    }

    void ShowDetails(bool show)
    {
        if (log.Visible == show) return;
        int extra = log.Height + (log.Top - details.Bottom);
        log.Visible = show;
        ClientSize = new Size(ClientSize.Width,
                              ClientSize.Height + (show ? extra : -extra));
        details.Text = show ? "Hide details" : "Show details";
    }

    // ---- background thread ------------------------------------------------
    void Run()
    {
        try
        {
            string python = null, prefix = "";
            // The installer brings its own Python; the ZIP does not.
            foreach (string[] candidate in new[] {
                new[] { Path.Combine(root, "python", "python.exe"), "" },
                new[] { "py", "-3.11 " }, new[] { "python3.11", "" },
                new[] { "python", "" } })
                if (IsPython311(candidate[0], candidate[1]))
                {
                    python = candidate[0];
                    prefix = candidate[1];
                    break;
                }
            if (python == null)
            {
                PythonMissing = true;
                Ui(Close);
                return;
            }
            windowsBefore = AppWindows();
            var start = Hidden(python, prefix + "bootstrap.py");
            start.StandardOutputEncoding = start.StandardErrorEncoding =
                Encoding.UTF8;
            start.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8:replace";
            bootstrap = Process.Start(start);
            if (closing) { Kill(); return; }
            Read(bootstrap.StandardOutput);
            Read(bootstrap.StandardError);
            // Not until the pipes close: only the process counts.
            while (!bootstrap.WaitForExit(200)) { }
            Thread.Sleep(200);
            int code = bootstrap.ExitCode;
            if (code == 0) { launched = true; Ui(AppStarted); }
            else Ui(delegate { Failed("GUINEO could not start."); });
        }
        catch (Exception exc)
        {
            Ui(delegate { Append(exc.ToString());
                          Failed("GUINEO could not start."); });
        }
    }

    ProcessStartInfo Hidden(string file, string arguments)
    {
        var start = new ProcessStartInfo(file, arguments);
        start.WorkingDirectory = root;
        start.UseShellExecute = false;
        start.CreateNoWindow = true;
        start.RedirectStandardOutput = start.RedirectStandardError = true;
        return start;
    }

    bool IsPython311(string file, string prefix)
    {
        try
        {
            using (Process p = Process.Start(Hidden(file, prefix +
                "-c \"import sys; print('%d.%d' % sys.version_info[:2])\"")))
            {
                p.ErrorDataReceived += delegate { };
                p.BeginErrorReadLine();
                string text = p.StandardOutput.ReadToEnd();
                p.WaitForExit();
                return p.ExitCode == 0 && text.Trim() == "3.11";
            }
        }
        catch (Exception) { return false; }      // not on this computer
    }

    void Read(StreamReader reader)
    {
        var thread = new Thread(delegate()
        {
            var line = new StringBuilder();
            var shown = Stopwatch.StartNew();
            bool progress = false;
            try
            {
                for (int c = reader.Read(); c >= 0; c = reader.Read())
                {
                    if (c != '\r' && c != '\n') { line.Append((char)c); continue; }
                    string text = line.ToString().Trim();
                    line.Length = 0;
                    if (text.Length == 0) continue;
                    // A progress bar redraws its line with \r, many times a
                    // second: status only, not one log line each.
                    progress = c == '\r' && reader.Peek() != '\n';
                    if (progress && shown.ElapsedMilliseconds < 200) continue;
                    shown.Restart();
                    bool bare = progress;
                    Ui(delegate { Show(text, bare); });
                }
            }
            catch (Exception) { }
        });
        thread.IsBackground = true;
        thread.Start();
    }

    void Ui(MethodInvoker action)
    {
        try { if (!closing) BeginInvoke(action); }
        catch (InvalidOperationException) { }    // the window is gone
    }

    // ---- window thread ----------------------------------------------------
    void Show(string text, bool progress)
    {
        if (!progress) Append(text);
        if (failed || launched) return;
        foreach (string level in new[] { "[INFO] ", "[WARNING] ", "[ERROR] " })
            if (text.StartsWith(level)) text = text.Substring(level.Length);
        if (!text.StartsWith("===")) status.Text = text.Trim();
    }

    void Append(string text)
    {
        if (log.TextLength > 200000) log.Clear();
        log.AppendText(text + "\r\n");
    }

    void Failed(string text)
    {
        failed = true;
        status.Text = text + " The details below say why.";
        bar.Style = ProgressBarStyle.Continuous;
        bar.Value = 0;
        openLog.Visible = true;
        ShowDetails(true);
        Activate();
    }

    void AppStarted()
    {
        Result = 0;
        status.Text = "Opening GUINEO...";
        waited.Start();
        appTimer.Start();
    }

    /// Stay until the app's own window is there, so there is no gap in
    /// which nothing seems to happen.
    void WaitForApp()
    {
        HashSet<int> now = AppWindows();
        now.ExceptWith(windowsBefore);
        if (now.Count > 0) { appTimer.Stop(); Close(); return; }
        if (waited.Elapsed.TotalSeconds < 90) return;
        appTimer.Stop();
        MessageBox.Show(this, "GUINEO has not opened its window yet. If it " +
            "does not appear, logs\\startup.log and logs\\crash.log say why.",
            "GUINEO", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        Close();
    }

    static HashSet<int> AppWindows()
    {
        var found = new HashSet<int>();
        foreach (Process p in Process.GetProcessesByName("python"))
            using (p)
                try
                {
                    if (p.MainWindowTitle.StartsWith("GUINEO")) found.Add(p.Id);
                }
                catch (Exception) { }
        return found;
    }

    void OnClosing(object sender, FormClosingEventArgs e)
    {
        bool running = bootstrap != null && !launched && !failed;
        if (running && e.CloseReason == CloseReason.UserClosing &&
            MessageBox.Show(this, "Stop starting GUINEO?\n\nA download " +
                "continues from where it is at the next start.", "GUINEO",
                MessageBoxButtons.YesNo, MessageBoxIcon.Question)
            != DialogResult.Yes)
        {
            e.Cancel = true;
            return;
        }
        closing = true;
        if (running && !launched) Kill();
    }

    void Kill()
    {
        // bootstrap.py and what it started (pip, its second stage).
        try
        {
            if (bootstrap.HasExited) return;
            using (Process p = Process.Start(Hidden("taskkill",
                       "/T /F /PID " + bootstrap.Id)))
                p.WaitForExit(5000);
        }
        catch (Exception) { }
    }
}
