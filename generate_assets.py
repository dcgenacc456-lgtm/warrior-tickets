import os
from pathlib import Path
from PIL import Image, ImageDraw

def create_svg():
    return '''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200" width="100%" height="100%">
  <defs>
    <radialGradient id="glow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="#ff3355" stop-opacity="0.6"/>
      <stop offset="100%" stop-color="#C41E3A" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="shieldGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ff2b4c"/>
      <stop offset="40%" stop-color="#C41E3A"/>
      <stop offset="100%" stop-color="#690918"/>
    </linearGradient>
    <linearGradient id="goldGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ffeaa7"/>
      <stop offset="50%" stop-color="#fdcb6e"/>
      <stop offset="100%" stop-color="#d68910"/>
    </linearGradient>
    <linearGradient id="bladeGrad" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffffff"/>
      <stop offset="50%" stop-color="#cbd5e1"/>
      <stop offset="100%" stop-color="#64748b"/>
    </linearGradient>
    <filter id="shadow" x="-20%" y="-20%" width="140%" height="140%">
      <feDropShadow dx="0" dy="6" stdDeviation="8" flood-color="#000000" flood-opacity="0.7"/>
    </filter>
  </defs>

  <!-- Ambient Glow -->
  <circle cx="100" cy="100" r="90" fill="url(#glow)"/>

  <!-- Crossed Swords -->
  <g filter="url(#shadow)">
    <!-- Sword 1 (left to right) -->
    <path d="M 40 160 L 160 40 L 166 46 L 46 166 Z" fill="url(#bladeGrad)"/>
    <polygon points="160,40 170,30 166,46" fill="#ffffff"/>
    <rect x="52" y="142" width="16" height="6" transform="rotate(45 60 145)" fill="url(#goldGrad)" rx="2"/>
    <circle cx="38" cy="168" r="5" fill="url(#goldGrad)"/>

    <!-- Sword 2 (right to left) -->
    <path d="M 160 160 L 40 40 L 34 46 L 154 166 Z" fill="url(#bladeGrad)"/>
    <polygon points="40,40 30,30 34,46" fill="#ffffff"/>
    <rect x="132" y="142" width="16" height="6" transform="rotate(-45 140 145)" fill="url(#goldGrad)" rx="2"/>
    <circle cx="162" cy="168" r="5" fill="url(#goldGrad)"/>
  </g>

  <!-- Central Shield -->
  <g filter="url(#shadow)">
    <path d="M 100 24 
             C 142 24, 168 34, 168 34 
             C 168 108, 140 148, 100 178 
             C 60 148, 32 108, 32 34 
             C 32 34, 58 24, 100 24 Z" 
          fill="url(#shieldGrad)" 
          stroke="url(#goldGrad)" 
          stroke-width="5" 
          stroke-linejoin="round"/>
    
    <!-- Shield Rim Inner Highlight -->
    <path d="M 100 32 
             C 136 32, 158 40, 158 40 
             C 158 102, 134 138, 100 164 
             C 66 138, 42 102, 42 40 
             C 42 40, 64 32, 100 32 Z" 
          fill="none" 
          stroke="rgba(255,255,255,0.2)" 
          stroke-width="2"/>

    <!-- Spartan / Warrior Helmet Emblem -->
    <!-- Helmet Crest -->
    <path d="M 100 44 C 114 44, 122 56, 122 68 C 112 62, 100 62, 100 62 C 100 62, 88 62, 78 68 C 78 56, 86 44, 100 44 Z" fill="url(#goldGrad)"/>
    
    <!-- Helmet Face / Visor -->
    <path d="M 72 74 
             C 72 64, 128 64, 128 74 
             L 130 110 
             C 130 134, 116 148, 100 152 
             C 84 148, 70 134, 70 110 Z" 
          fill="#1a1c24" 
          stroke="url(#goldGrad)" 
          stroke-width="3"/>

    <!-- T-shaped Eye Visor Opening -->
    <path d="M 80 92 L 120 92 L 120 100 L 105 100 L 105 136 L 95 136 L 95 100 L 80 100 Z" fill="#C41E3A"/>

    <!-- Cheeks protection angles -->
    <path d="M 74 112 L 88 126 L 88 112 Z" fill="url(#goldGrad)"/>
    <path d="M 126 112 L 112 126 L 112 112 Z" fill="url(#goldGrad)"/>
  </g>
</svg>'''

def generate_png_and_ico(output_dir):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    
    # Save SVG
    svg_path = out / "logo.svg"
    with open(svg_path, "w", encoding="utf-8") as f:
        f.write(create_svg())

    # Create high-res 512x512 raster image
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Outer Shield Points
    shield_pts = [
        (256, 50),
        (430, 75),
        (430, 260),
        (256, 450),
        (82, 260),
        (82, 75)
    ]
    
    # Glow/Shadow
    for offset in range(12, 0, -2):
        glow_pts = [
            (256, 50 - offset),
            (430 + offset, 75 - offset//2),
            (430 + offset, 260 + offset//2),
            (256, 450 + offset),
            (82 - offset, 260 + offset//2),
            (82 - offset, 75 - offset//2)
        ]
        alpha = int(25 * (1 - offset / 12))
        draw.polygon(glow_pts, fill=(196, 30, 58, alpha))

    # Crossed sword handles (background)
    draw.line([(90, 420), (420, 90)], fill=(220, 225, 235, 255), width=18)
    draw.line([(420, 420), (90, 90)], fill=(220, 225, 235, 255), width=18)

    # Gold guards
    draw.ellipse([70, 400, 110, 440], fill=(212, 160, 23, 255))
    draw.ellipse([400, 400, 440, 440], fill=(212, 160, 23, 255))
    
    # Shield Body
    draw.polygon(shield_pts, fill=(196, 30, 58, 255), outline=(230, 175, 46, 255), width=12)

    # Inner shield contour
    inner_pts = [
        (256, 75),
        (405, 95),
        (405, 250),
        (256, 420),
        (107, 250),
        (107, 95)
    ]
    draw.polygon(inner_pts, fill=(140, 18, 36, 255), outline=(255, 80, 100, 150), width=4)

    # Warrior Helmet on Shield
    # Crest
    draw.polygon([(256, 110), (310, 150), (256, 140), (202, 150)], fill=(230, 175, 46, 255))
    # Helmet Face
    draw.polygon([(185, 160), (327, 160), (335, 280), (256, 370), (177, 280)], fill=(22, 24, 34, 255), outline=(230, 175, 46, 255), width=8)
    
    # T-Visor
    # Horizontal eye slit
    draw.rectangle([205, 215, 307, 240], fill=(196, 30, 58, 255))
    # Vertical nose/mouth slit
    draw.rectangle([244, 215, 268, 330], fill=(196, 30, 58, 255))

    # Save PNG
    png_path = out / "logo.png"
    img.save(png_path, "PNG")

    # Save ICO (multiple sizes: 16, 32, 48, 64)
    ico_path = out / "favicon.ico"
    img.save(ico_path, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])

if __name__ == "__main__":
    import sys
    dirs = [
        Path("web/static/assets"),
        Path("assets")
    ]
    for d in dirs:
        generate_png_and_ico(d)
        print(f"Generated logo & favicon in {d}")
