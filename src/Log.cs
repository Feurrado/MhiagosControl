using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace MhiagosControl
{
    /// <summary>
    /// Registro em arquivo com rotacao simples.
    ///
    /// Um aplicativo que roda semanas em segundo plano nao pode falhar em
    /// silencio: sem isso, um erro intermitente as 3 da manha e indistinguivel
    /// de "parou de funcionar sozinho".
    /// </summary>
    public static class Log
    {
        private const long MaxBytes = 512 * 1024;
        private static readonly object _lock = new object();
        private static string _path;

        public static string Path { get { return _path; } }

        static Log()
        {
            try
            {
                _path = System.IO.Path.Combine(Paths.DataDir, "log.txt");
            }
            catch { _path = null; }
        }

        public static void Write(string message)
        {
            Emit("INFO ", message);
        }

        public static void Error(string context, Exception ex)
        {
            string detail = context;
            if (ex != null)
            {
                detail += " :: " + ex.GetType().Name + ": " + ex.Message;
                if (ex.InnerException != null)
                    detail += " <- " + ex.InnerException.Message;

                // Sem as primeiras linhas da pilha, uma NullReferenceException
                // diz apenas que algo era nulo - nao onde. Registrar o topo da
                // pilha transforma o log em diagnostico de verdade.
                detail += Environment.NewLine + Frames(ex, 6);
            }
            Emit("ERRO ", detail);
        }

        private static string Frames(Exception ex, int max)
        {
            try
            {
                Exception deepest = ex;
                while (deepest.InnerException != null) deepest = deepest.InnerException;
                if (string.IsNullOrEmpty(deepest.StackTrace)) return "        (sem pilha)";

                string[] lines = deepest.StackTrace.Split(new string[] { Environment.NewLine }, StringSplitOptions.RemoveEmptyEntries);
                StringBuilder sb = new StringBuilder();
                for (int i = 0; i < lines.Length && i < max; i++)
                {
                    if (i > 0) sb.AppendLine();
                    sb.Append("        " + lines[i].Trim());
                }
                return sb.ToString();
            }
            catch { return "        (pilha indisponivel)"; }
        }

        // Uma falha que se repete a cada minuto (servidor fora do ar) enchia o
        // arquivo: 3.400 linhas iguais empurravam o que importa para o .1 e
        // dali para o lixo. A mesma mensagem dentro desta janela vira so uma
        // contagem, escrita na proxima vez que ela passa.
        internal static readonly TimeSpan JanelaRepetida = TimeSpan.FromMinutes(15);
        private static readonly System.Collections.Generic.Dictionary<string, KeyValuePair<DateTime, int>> _vistas =
            new System.Collections.Generic.Dictionary<string, KeyValuePair<DateTime, int>>();

        /// <summary>
        /// Decide se a mensagem entra agora. Devolve false para repeticao dentro da
        /// janela; "repetidas" traz quantas foram engolidas desde a ultima gravada.
        /// </summary>
        internal static bool Entra(string message, DateTime agora, out int repetidas)
        {
            repetidas = 0;
            if (message == null) return true;
            KeyValuePair<DateTime, int> v;
            if (_vistas.TryGetValue(message, out v) && agora - v.Key < JanelaRepetida && agora >= v.Key)
            {
                _vistas[message] = new KeyValuePair<DateTime, int>(v.Key, v.Value + 1);
                return false;
            }
            if (v.Value > 0) repetidas = v.Value;
            if (_vistas.Count > 300) _vistas.Clear();
            _vistas[message] = new KeyValuePair<DateTime, int>(agora, 0);
            return true;
        }

        internal static void EsquecerRepetidas() { lock (_lock) _vistas.Clear(); }

        private static void Emit(string level, string message)
        {
            if (_path == null) return;
            lock (_lock)
            {
                try
                {
                    int repetidas;
                    if (!Entra(message, DateTime.Now, out repetidas)) return;
                    if (repetidas > 0) message += " (repetida " + repetidas + " vezes desde a ultima)";
                    Rotate();
                    string line = string.Format("{0:yyyy-MM-dd HH:mm:ss} {1} {2}{3}",
                        DateTime.Now, level, message, Environment.NewLine);
                    File.AppendAllText(_path, line, Encoding.UTF8);
                }
                catch { /* registro nunca deve derrubar o aplicativo */ }
            }
        }

        private static void Rotate()
        {
            try
            {
                FileInfo fi = new FileInfo(_path);
                if (!fi.Exists || fi.Length < MaxBytes) return;
                string old = _path + ".1";
                if (File.Exists(old)) File.Delete(old);
                File.Move(_path, old);
            }
            catch { }
        }
    }

    /// <summary>Localizacao dos dados do aplicativo.</summary>
    /// <remarks>
    /// Regra de seguranca: o app roda elevado e esta pasta e gravavel sem
    /// elevacao. Nada lido daqui pode virar caminho executado ou biblioteca
    /// carregada - so dados. Quem precisar disso confere a origem antes, como
    /// HwInfo.Adotar e AliasDoWindows fazem.
    /// </remarks>
    public static class Paths
    {
        /// <summary>
        /// %LOCALAPPDATA%\MhiagosControl
        ///
        /// Escrever no diretorio do executavel funciona por acidente quando ele
        /// esta numa pasta gravavel, e quebra em Program Files. Dados de um
        /// unico usuario, em uma unica maquina, pertencem ao LocalApplicationData.
        /// </summary>
        public static string DataDir
        {
            get
            {
                string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
                string dir = System.IO.Path.Combine(local, "MhiagosControl");
                if (!Directory.Exists(dir)) Directory.CreateDirectory(dir);
                return dir;
            }
        }

        /// <summary>Pasta onde o executavel esta (usada so para migracao).</summary>
        public static string ExeDir
        {
            get
            {
                return System.IO.Path.GetDirectoryName(
                    System.Reflection.Assembly.GetExecutingAssembly().Location);
            }
        }
    }
}
