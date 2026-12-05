from __future__ import annotations


def generate_koreader_manga_profile_lua(profile_name: str = "KomaHub Manga RTL") -> str:
    """
    Generate a ready-to-use KOReader `profiles.lua` configuration for manga reading:
    - Locks Right-to-Left (RTL) page progression
    - Auto-crops residual margins & sets Fit-to-Page / Fit-to-Width smoothly
    - Enables crisp E-Ink dithering & contrast
    - Auto-executes on CBZ/EPUB manga folders to eliminate tedious per-book setup
    """
    safe_name = profile_name.replace('"', "")
    return f"""-- Gerado pelo KomaHub — Perfil otimizado de Mangá para KOReader
-- Como instalar:
--   1. Conecte seu e-reader (ou acesse a pasta koreader/settings/ no Android/Kobo/Kindle)
--   2. Copie o bloco ["{safe_name}"] para dentro do seu arquivo koreader/settings/profiles.lua
--      (ou renomeie este arquivo para profiles.lua se ainda não existir um)
--   3. No KOReader: Menu Superior -> Ferramentas -> Perfis -> "{safe_name}" -> Executar!

return {{
    ["{safe_name}"] = {{
        ["settings"] = {{
            ["order"] = {{
                [1] = "kopt_page_direction",
                [2] = "kopt_zoom_mode_type",
                [3] = "kopt_page_margin",
                [4] = "kopt_trim_page",
                [5] = "kopt_contrast",
                [6] = "kopt_hw_dithering",
                [7] = "copt_visible_pages",
                [8] = "readermenu_tab_index",
            }},
        }},
        -- Direcao de leitura Mangá: Direita -> Esquerda (1 = RTL)
        ["kopt_page_direction"] = 1,
        -- Modo de zoom: Ajustar a pagina inteira (2 = page) sem cortes bruscos
        ["kopt_zoom_mode_type"] = 2,
        -- Margem minima para maximo aproveitamento da tela E-Ink
        ["kopt_page_margin"] = 0,
        -- Auto-crop suave de margens residuais (1 = auto)
        ["kopt_trim_page"] = 1,
        -- Contraste equilibrado para tracos nitidos
        ["kopt_contrast"] = 1.0,
        -- Dithering por hardware quando disponivel no dispositivo
        ["kopt_hw_dithering"] = 1,
        -- Uma pagina por vez (ideal para 6" e 7")
        ["copt_visible_pages"] = 1,
        ["readermenu_tab_index"] = 1,
    }},
}}
"""
