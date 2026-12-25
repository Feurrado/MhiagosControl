using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Drawing.Text;
using System.Threading;
using System.Windows.Forms;

namespace MhiagosControl
{
    /// <summary>
    /// O que a janela nova mostra enquanto a pagina ainda nao esta desenhada com os dados (a primeira
    /// abertura): o logo do ventilador, o nome, um arco girando e, se demorar, "Abrindo...". Fica no
    /// lugar do retangulo escuro vazio. A pagina entra por cima com a propria animacao dela, e esta
    /// tela some sem mudar nada de lugar: ocupa a janela inteira, com a mesma cor de fundo.
    ///
    /// O arco gira numa thread propria, que desenha direto na janela: a abertura prende a
    /// thread da interface (WebView2, leituras), e um Timer dela deixava o arco parado
    /// justamente enquanto esta tela esta a vista.
    /// </summary>
    internal sealed class TelaDeAbertura : Control
    {
        private const int QuadroMs = 16;
        private const double GrausPorMs = 0.27;

        /// <summary>Uma rodada do giro; Parar vale so para ela, e uma nova nao espera a antiga sair.</summary>
        private sealed class Giro { public volatile bool Parar; }

        private readonly Image _logo;
        private readonly object _travaDoArco = new object();
        private Rectangle _arco;   // onde o arco esta; vazio ate a primeira pintura
        private Giro _giro;
        private int _quadros;
        private string _legenda = "";

        public TelaDeAbertura()
        {
            SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
            TabStop = false;
            _logo = Assets.AppImage(128);
        }

        /// <summary>O texto discreto abaixo do arco (so aparece se a abertura demorar).</summary>
        public void MostrarLegenda(string texto)
        {
            _legenda = texto ?? "";
            Invalidate();
        }

        protected override void OnVisibleChanged(EventArgs e)
        {
            base.OnVisibleChanged(e);
            Girar(Visible && IsHandleCreated);
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Girar(Visible);
        }

        protected override void OnHandleDestroyed(EventArgs e)
        {
            Girar(false);
            base.OnHandleDestroyed(e);
        }

        /// <summary>Quadros que a thread do giro ja desenhou (testes).</summary>
        internal int Quadros { get { return Thread.VolatileRead(ref _quadros); } }

        private void Girar(bool ligar)
        {
            if (_giro != null) { _giro.Parar = true; _giro = null; }
            if (!ligar) return;
            Giro giro = new Giro();
            _giro = giro;
            IntPtr janela = Handle;
            Color fundo = BackColor, trilho = Ui.Border, ponta = Ui.Accent;
            float traco = Traco;
            Thread t = new Thread(delegate() { Desenhar(giro, janela, fundo, trilho, ponta, traco); });
            t.IsBackground = true;
            t.Name = "abertura";
            t.Start();
        }

        private void Desenhar(Giro giro, IntPtr janela, Color fundo, Color trilho, Color ponta, float traco)
        {
            Bitmap quadro = null;
            try
            {
                while (!giro.Parar)
                {
                    Rectangle arco;
                    lock (_travaDoArco) arco = _arco;
                    if (arco.Width > 0)
                    {
                        int folga = (int)Math.Ceiling(traco) + 1, lado = arco.Width + 2 * folga;
                        if (quadro == null || quadro.Width != lado)
                        {
                            if (quadro != null) quadro.Dispose();
                            quadro = new Bitmap(lado, lado);
                        }
                        using (Graphics g = Graphics.FromImage(quadro))
                        {
                            g.Clear(fundo);
                            g.SmoothingMode = SmoothingMode.AntiAlias;
                            Arco(g, new Rectangle(folga, folga, arco.Width, arco.Height), trilho, ponta, traco);
                        }
                        if (giro.Parar) return;
                        using (Graphics g = Graphics.FromHwnd(janela))
                            g.DrawImage(quadro, new Rectangle(arco.X - folga, arco.Y - folga, lado, lado));
                        Interlocked.Increment(ref _quadros);
                    }
                    Thread.Sleep(QuadroMs);
                }
            }
            catch (Exception ex)
            {
                // A janela pode sumir entre a conferencia e o desenho; sem o giro a abertura segue.
                if (!giro.Parar) Log.Write("abertura: giro parou (" + ex.GetType().Name + ")");
            }
            finally { if (quadro != null) quadro.Dispose(); }
        }

        private static float Traco { get { return Math.Max(2f, Ui.S(2)); } }

        /// <summary>O trilho e a ponta, no angulo deste instante (pelo relogio: igual nas duas threads).</summary>
        private static void Arco(Graphics g, Rectangle r, Color trilho, Color cor, float traco)
        {
            float angulo = (float)((Environment.TickCount & int.MaxValue) * GrausPorMs % 360);
            using (Pen fundo = new Pen(trilho, traco))
                g.DrawEllipse(fundo, r);
            using (Pen ponta = new Pen(cor, traco))
            {
                ponta.StartCap = LineCap.Round; ponta.EndCap = LineCap.Round;
                g.DrawArc(ponta, r, angulo, 100f);
            }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            Graphics g = e.Graphics;
            g.Clear(BackColor);
            g.SmoothingMode = SmoothingMode.AntiAlias;
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.TextRenderingHint = TextRenderingHint.ClearTypeGridFit;
            int cx = Width / 2;
            // O bloco (logo, nome, arco, legenda) fica um pouco acima do centro, como o olho espera.
            int lado = Ui.S(72);
            int topo = Height / 2 - Ui.S(96);
            if (_logo != null) g.DrawImage(_logo, new Rectangle(cx - lado / 2, topo, lado, lado));
            using (StringFormat f = new StringFormat { Alignment = StringAlignment.Center })
            using (SolidBrush nome = new SolidBrush(Ui.Text))
                g.DrawString("Mhiagos Control", Ui.FontSemi, nome, new PointF(cx, topo + lado + Ui.S(14)), f);

            int d = Ui.S(22);
            Rectangle arco = new Rectangle(cx - d / 2, topo + lado + Ui.S(52), d, d);
            Arco(g, arco, Ui.Border, Ui.Accent, Traco);
            lock (_travaDoArco) _arco = arco;
            if (_legenda.Length > 0)
                using (StringFormat f = new StringFormat { Alignment = StringAlignment.Center })
                using (SolidBrush m = new SolidBrush(Ui.Muted))
                    g.DrawString(_legenda, Ui.FontSemi, m, new PointF(cx, arco.Bottom + Ui.S(12)), f);
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing)
            {
                Girar(false);
                if (_logo != null) _logo.Dispose();
            }
            base.Dispose(disposing);
        }
    }
}
