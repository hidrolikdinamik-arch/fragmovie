// CS2-Fragmovie-Kur.exe: programı bir klasöre çıkarır ve kurar. Yönetici izni istemez.
// Program zip'i bu exe'nin sonuna eklenir (paketle.py): [exe][zip][zip boyu, 8 bayt]["FRAGMOV1"]
// Windows'un kendi C# 5 derleyicisiyle derlenir.
//   CS2-Fragmovie-Kur.exe /sessiz C:\klasor    pencere açmadan kurar (deneme için)
using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Net;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Windows.Forms;

[assembly: AssemblyTitle("CS2 Fragmovie Kurulum")]
[assembly: AssemblyProduct("CS2 Fragmovie")]

class SetupError : Exception { public SetupError(string message) : base(message) { } }

// Dosyanın bir bölümünü ayrı bir dosya gibi okutur; zip'i önce diske kopyalamak gerekmez.
class Part : Stream
{
    readonly Stream file; readonly long start, length; long position;
    public Part(Stream file, long start, long length) { this.file = file; this.start = start; this.length = length; }
    public override int Read(byte[] buffer, int offset, int count)
    {
        count = (int)Math.Min(count, length - position);
        if (count <= 0) return 0;
        file.Position = start + position;
        int read = file.Read(buffer, offset, count);
        position += read;
        return read;
    }
    public override long Seek(long offset, SeekOrigin origin)
    {
        return position = offset + (origin == SeekOrigin.Begin ? 0 : origin == SeekOrigin.End ? length : position);
    }
    public override bool CanRead { get { return true; } }
    public override bool CanSeek { get { return true; } }
    public override bool CanWrite { get { return false; } }
    public override long Length { get { return length; } }
    public override long Position { get { return position; } set { position = value; } }
    public override void Flush() { }
    public override void SetLength(long value) { throw new NotSupportedException(); }
    public override void Write(byte[] buffer, int offset, int count) { throw new NotSupportedException(); }
}

static class Setup
{
    const string Name = "CS2-Fragmovie";
    const string Program = "http://127.0.0.1:8777/api/";

    static bool IsOurs(string folder) { return File.Exists(Path.Combine(folder, "fragmovie", "web.py")); }

    public static string Resolve(string folder)
    {
        folder = Path.GetFullPath(folder.Trim());
        if (folder.Any(c => c > 127)) throw new SetupError("Klasör yolunda Türkçe ya da özel harf olmasın. Örnek: C:\\" + Name);
        // Başka dosyaların arasına dağılmasın.
        if (Directory.Exists(folder) && Directory.EnumerateFileSystemEntries(folder).Any() && !IsOurs(folder))
            folder = Path.Combine(folder, Name);
        if (new DriveInfo(Path.GetPathRoot(folder)).AvailableFreeSpace < 3L << 30)
            throw new SetupError("Bu diskte yeterli yer yok. En az 3 GB, kayıtlar için 20 GB önerilir.");
        return folder;
    }

    static int Ask(string path, string method)
    {
        var request = (HttpWebRequest)WebRequest.Create(Program + path);
        request.Method = method; request.Timeout = 5000; request.Proxy = null; request.ContentLength = 0;
        try { using (var response = (HttpWebResponse)request.GetResponse()) return (int)response.StatusCode; }
        catch (WebException e)
        {
            var response = e.Response as HttpWebResponse;
            if (response == null) return 0;
            using (response) return (int)response.StatusCode;
        }
    }

    static void StopRunning()
    {
        if (Ask("merhaba", "GET") == 0) return;
        int answer = Ask("kapat", "POST");
        if (answer == 409) throw new SetupError("Program şu an kayıt yapıyor. Bitince yeniden dene.");
        for (int i = 0; answer == 200 && i < 30; i++)
        {
            if (Ask("merhaba", "GET") == 0) { Thread.Sleep(1000); return; }
            Thread.Sleep(500);
        }
        throw new SetupError("Programın eski sürümü açık. Siyah pencereyi kapatıp yeniden dene.");
    }

    public static string Run(string folder, Action<int, string> progress)
    {
        folder = Resolve(folder);
        progress(0, "Hazırlanıyor");
        StopRunning();
        if (IsOurs(folder))
            foreach (var old in new[] { "arac", "fragmovie" }) // demolar, videolar ve ayarlar kalır
                if (Directory.Exists(Path.Combine(folder, old))) Directory.Delete(Path.Combine(folder, old), true);
        Extract(folder, progress);
        progress(95, "Ayarlanıyor");
        string output = Install(folder);
        Shortcut(folder);
        progress(100, "Bitti");
        return output;
    }

    static void Extract(string folder, Action<int, string> progress)
    {
        using (var self = File.OpenRead(Assembly.GetExecutingAssembly().Location))
        {
            var tail = new byte[16];
            self.Seek(-16, SeekOrigin.End);
            if (self.Read(tail, 0, 16) != 16 || Encoding.ASCII.GetString(tail, 8, 8) != "FRAGMOV1")
                throw new SetupError("Kurulum dosyası eksik inmiş. Siteden yeniden indir.");
            long size = BitConverter.ToInt64(tail, 0);
            using (var zip = new ZipArchive(new Part(self, self.Length - 16 - size, size), ZipArchiveMode.Read))
            {
                int done = 0, shown = -1;
                foreach (var entry in zip.Entries)
                {
                    string target = Path.Combine(folder, entry.FullName.Substring(Name.Length + 1).Replace('/', '\\'));
                    if (!(Path.GetFileName(target) == "config.json" && File.Exists(target)))
                    {
                        Directory.CreateDirectory(Path.GetDirectoryName(target));
                        entry.ExtractToFile(target, true);
                    }
                    int percent = (int)(95L * ++done / zip.Entries.Count);
                    if (percent != shown) progress(shown = percent, "Dosyalar çıkarılıyor");
                }
            }
        }
    }

    static string Install(string folder)
    {
        var info = new ProcessStartInfo(Path.Combine(folder, @"arac\python\python.exe"), "-X utf8 -m fragmovie.install")
        {
            WorkingDirectory = folder, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8,
        };
        var text = new StringBuilder();
        DataReceivedEventHandler collect = (s, e) => { if (e.Data != null) lock (text) text.AppendLine(e.Data); };
        using (var process = new Process { StartInfo = info })
        {
            process.OutputDataReceived += collect; process.ErrorDataReceived += collect;
            process.Start(); process.BeginOutputReadLine(); process.BeginErrorReadLine();
            // Süresiz WaitForExit kullanılmaz: arka planda açılan program çıktı borusunu açık tutabilir.
            if (!process.WaitForExit(180000)) throw new SetupError("Kurulum yanıt vermedi:\n" + text);
            Thread.Sleep(500);
            lock (text)
            {
                if (process.ExitCode != 0) throw new SetupError(text.ToString());
                return text.ToString();
            }
        }
    }

    static void Shortcut(string folder)
    {
        try
        {
            string desktop = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
            dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell"));
            dynamic link = shell.CreateShortcut(Path.Combine(desktop, "CS2 Fragmovie.lnk"));
            link.TargetPath = Path.Combine(folder, @"arac\python\pythonw.exe");
            link.Arguments = "\"" + Path.Combine(folder, @"fragmovie\start.py") + "\" --open";
            link.WorkingDirectory = folder;
            link.IconLocation = Path.Combine(folder, @"arac\hlae\HLAE.exe") + ",0";
            link.Save();
        }
        catch (Exception) { } // kısayol olmasa da program siteden açılır
    }
}

class Window : Form
{
    readonly TextBox path = new TextBox { Left = 20, Top = 96, Width = 380, Text = @"C:\CS2-Fragmovie" };
    readonly Button browse = new Button { Left = 410, Top = 94, Width = 90, Height = 27, Text = "Değiştir" };
    readonly Button go = new Button { Left = 380, Top = 290, Width = 120, Height = 36, Text = "Kur" };
    readonly ProgressBar bar = new ProgressBar { Left = 20, Top = 136, Width = 480, Height = 16 };
    readonly TextBox log = new TextBox { Left = 20, Top = 162, Width = 480, Height = 116, Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical };
    bool busy, finished;

    Window()
    {
        Text = "CS2 Fragmovie Kurulum"; ClientSize = new Size(520, 340); Font = new Font("Segoe UI", 9.5f);
        FormBorderStyle = FormBorderStyle.FixedDialog; MaximizeBox = false; StartPosition = FormStartPosition.CenterScreen;
        Controls.Add(new Label { Left = 20, Top = 12, Width = 480, Height = 60, Text = "Demolarından video çıkaran programı kurar. Steam'de CS2 ve NVIDIA ekran kartı gerekir.\nMasaüstüne kısayol koyar ve siteden açılabilmesi için bu kullanıcıya kaydeder." });
        Controls.Add(new Label { Left = 20, Top = 74, Width = 480, Height = 20, Text = "Kurulacak klasör:" });
        Controls.AddRange(new Control[] { path, browse, bar, log, go });
        AcceptButton = go;
        browse.Click += (s, e) =>
        {
            using (var dialog = new FolderBrowserDialog())
                if (dialog.ShowDialog(this) == DialogResult.OK) path.Text = Path.Combine(dialog.SelectedPath, "CS2-Fragmovie");
        };
        go.Click += (s, e) => { if (finished) Close(); else Begin(); };
        FormClosing += (s, e) => { if (busy) e.Cancel = true; };
    }

    void Begin()
    {
        busy = true; go.Enabled = path.Enabled = browse.Enabled = false; log.Text = "";
        string folder = path.Text;
        new Thread(() =>
        {
            string text; bool ok = false;
            try
            {
                text = Setup.Run(folder, (percent, what) => BeginInvoke((Action)(() => { bar.Value = percent; go.Text = what == "Bitti" ? "Kapat" : "%" + percent; })));
                ok = true;
            }
            catch (Exception e) { text = (e is SetupError ? "" : "Kurulamadı: ") + e.Message; }
            Invoke((Action)(() =>
            {
                busy = false; finished = ok; go.Enabled = true; go.Text = ok ? "Kapat" : "Yeniden dene";
                path.Enabled = browse.Enabled = !ok;
                log.Text = text.Trim().Replace("\r\n", "\n").Replace("\n", "\r\n");
                log.SelectionStart = log.TextLength; log.ScrollToCaret();
            }));
        }) { IsBackground = true }.Start();
    }

    [STAThread]
    static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "/sessiz")
        {
            string report = args[1].TrimEnd('\\') + "-kurulum.txt";
            try { File.WriteAllText(report, Setup.Run(args[1], (p, w) => { })); return 0; }
            catch (Exception e) { File.WriteAllText(report, e.ToString()); return 1; }
        }
        Application.EnableVisualStyles();
        Application.Run(new Window());
        return 0;
    }
}
