import { extendTheme, theme as chakraTheme, type ThemeConfig } from "@chakra-ui/react";
import { SERVICE_ACCENT } from "../config/serviceMetadata";

/**
 * Product visual system — cool slate neutrals, blue primary actions.
 * Service/task-type colours stay independent of the action colour.
 */
const ink = {
  50: "#F8FAFC",
  100: "#F0F4F9",
  200: "#E3EAF2",
  300: "#B3C0D0",
  400: "#7C8BA0",
  500: "#5A6A80",
  600: "#3E4C61",
  700: "#1E293B",
  800: "#0F172A",
  900: "#0B1220",
};

/** Page background (100) and plain surfaces (200). */
const light = {
  100: "#F8FAFC",
  200: "#FFFFFF",
};

/** Kept for existing create-toolbar call sites. */
const create = {
    50: "#F8FAFC",
    100: "#F0F4F9",
    200: "#E3EAF2",
    300: "#B3C0D0",
    400: "#7C8BA0",
    500: "#1E293B",
    600: "#0F172A",
    700: "#0B1220",
    800: "#0B1220",
    900: "#0B1220",
};

/** The interaction accent in light mode: a muted indigo, 500 being the solid colour
 * (#5E6AD2, as in dark mode). It is both `brand` and `blue`, so every blue action,
 * tab, link and focus ring uses it. Not a service's identity colour. */
const brand = {
  50: "#F1F2FC",
  100: "#E3E5F8",
  200: "#C7CBF1",
  300: "#A6ADE8",
  400: "#7F88DD",
  500: "#5E6AD2",
  600: "#4E59BE",
  700: "#414AA0",
  800: "#363D80",
  900: "#2B3164",
};

/**
 * Dark mode ("black"): near-black canvas and surfaces, light slate text. The
 * neutral scales below are mode-aware (semantic tokens with the same names), so
 * `ink.700` text and `ink.200` borders follow the mode with no per-component
 * code. Light-mode values are the original palettes, unchanged.
 */
const DARK_NEUTRAL: Record<string, string> = {
  50: "#161616",
  100: "#1C1C1C",
  200: "#262626",
  300: "#333333",
  400: "#6E6E6E",
  500: "#8F8F8F",
  600: "#A1A1A1",
  700: "#EDEDED",
  800: "#F5F5F5",
  900: "#FAFAFA",
};

const DARK_SURFACES = {
  canvas: "#0A0A0A",
  surface: "#111111",
  surfaceRaised: "#161616",
  tooltip: "#262626",
};

/** The dark-mode accent, a muted indigo, replacing blue (and brand) at every shade:
 * translucent tints (50, 100), accent 200-500 (500 is the solid colour), and lighter
 * shades (600-900) for text on black. */
const INDIGO = "#5E6AD2";
const DARK_ACCENT: Record<string, string> = {
  50: rgba(INDIGO, 0.12),
  100: rgba(INDIGO, 0.2),
  200: "#C6CAF4",
  300: "#A5ACEE",
  400: "#7C85E3",
  500: INDIGO,
  600: "#8E96EA",
  700: "#A5ACEE",
  800: "#C6CAF4",
  900: "#E2E4FA",
};

/** Accent shades that change in dark mode (blue and brand are replaced whole, see
 * DARK_ACCENT): tints (50, 100) used as backgrounds become
 * translucent; 600-900, used as text, lighten so they stay readable on black. 200-500
 * stay, as Chakra's own dark styles use them. Where the theme paints a background with
 * 600 (danger buttons, solid alerts), dark mode uses 500. */
const ACCENTS = ["green", "red", "orange", "yellow", "teal", "purple", "cyan", "pink"] as const;

type Scale = Record<string, string>;

function rgba(hex: string, alpha: number): string {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

function modeScale(light: Scale, dark: Scale) {
  return Object.fromEntries(Object.keys(light).map((shade) => [shade, { default: light[shade], _dark: dark[shade] }]));
}

function accentScale(c: Scale) {
  return {
    50: { default: c[50], _dark: rgba(c[500], 0.12) },
    100: { default: c[100], _dark: rgba(c[500], 0.2) },
    600: { default: c[600], _dark: c[400] },
    700: { default: c[700], _dark: c[300] },
    800: { default: c[800], _dark: c[200] },
    900: { default: c[900], _dark: c[100] },
  };
}

/** Service accents as `service.<id>.<shade>`: the pastel shades (50, 300) become
 * translucent tints of the service colour in dark mode. */
function serviceAccents() {
  return Object.fromEntries(
    Object.entries(SERVICE_ACCENT).map(([id, a]) => [
      id,
      {
        50: { default: a[50], _dark: rgba(a[600], 0.14) },
        300: { default: a[300], _dark: rgba(a[600], 0.3) },
        400: { default: a[400], _dark: a[400] },
        600: { default: a[600], _dark: a[600] },
      },
    ]),
  );
}

/** Chakra's outline variant draws fields with `border: 1px solid`, which comes after any
 * borderColor in the generated rule and so resets the colour to currentColor, the text
 * colour. The shorthand itself names `fieldBorder` instead: a light slate in light mode, a dim
 * border in dark; hover darkens or brightens it. Focus and invalid rules still apply. */
const OUTLINE_FIELD = {
  border: "1px solid var(--chakra-colors-fieldBorder)",
  _hover: { borderColor: "ink.400", _dark: { borderColor: DARK_NEUTRAL[400] } },
};

const config: ThemeConfig = { initialColorMode: "light", useSystemColorMode: false };

// Geist and Geist Mono are loaded by the <link> in src/pages/_document.tsx.
const FONT = '"Geist", "Inter", system-ui, -apple-system, sans-serif';
const MONO_FONT = '"Geist Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';

/** A hairline lift and a top highlight on primary buttons. */
const PRIMARY_DEPTH = "0 1px 2px rgba(16, 24, 40, 0.12), inset 0 1px 0 rgba(255, 255, 255, 0.12)";

/** A solid indigo ring around the focused control (at least 3:1 on both surfaces). */
const FOCUS_RING = "0 0 0 2px var(--chakra-colors-blue-500)";

/** Danger / warning only. Create/Save/Update use blue even if a page still passes green/ink. */
const SOLID_SEMANTIC = new Set(["red", "orange", "yellow"]);
/** Ghost/outline keep green for publish/success and red for destructive. */
const GHOST_SEMANTIC = new Set(["red", "green", "orange", "yellow", "teal"]);

/** Alert colours per status. `solid` is the solid variant's background in dark mode: the light
 * 600 hex, since the 600 token turns light in dark mode and white text needs a dark fill. */
function alertPalette(status?: string) {
  switch (status) {
    case "success":
      return { bg: "green.50", fg: "green.800", accent: "green.600", solid: chakraTheme.colors.green[600] };
    case "warning":
      return { bg: "orange.50", fg: "orange.900", accent: "orange.600", solid: chakraTheme.colors.orange[600] };
    case "error":
      return { bg: "red.50", fg: "red.800", accent: "red.600", solid: chakraTheme.colors.red[600] };
    default:
      return { bg: "blue.50", fg: "blue.800", accent: "blue.600", solid: brand[600] };
  }
}

function buttonSolid(colorScheme?: string) {
  const c = colorScheme ?? "ink";
  if (SOLID_SEMANTIC.has(c)) {
    const raw = chakraTheme.colors[c as "red" | "orange" | "yellow"];
    return {
      bg: `${c}.600`,
      color: "white",
      _hover: { bg: `${c}.700`, _disabled: { bg: `${c}.600` } },
      _active: { bg: `${c}.800` },
      // Raw hexes: in dark mode the tokens turn light, and white text needs a dark fill.
      _dark: {
        bg: raw[600],
        _hover: { bg: raw[700], _disabled: { bg: raw[600] } },
        _active: { bg: raw[800] },
      },
    };
  }
  return {
    bg: "blue.500",
    color: "white",
    boxShadow: PRIMARY_DEPTH,
    _hover: { bg: "blue.600", _disabled: { bg: "blue.500" } },
    _active: { bg: "blue.700" },
    // Darker on hover and press in both modes; the dark-mode 600/700 tokens are light text shades.
    _dark: { _hover: { bg: brand[600], _disabled: { bg: "blue.500" } }, _active: { bg: brand[700] } },
  };
}

function buttonOutline(colorScheme?: string) {
  const c = colorScheme ?? "ink";
  if (GHOST_SEMANTIC.has(c)) {
    return {
      border: "1px solid",
      borderColor: `${c}.500`,
      color: `${c}.700`,
      bg: "surface",
      _hover: { bg: `${c}.50`, _disabled: { bg: "surface" } },
    };
  }
  return {
    border: "1px solid",
    borderColor: "ink.200",
    color: "ink.800",
    bg: "surface",
    _hover: { bg: "ink.50", borderColor: "ink.300", _disabled: { bg: "surface" } },
    _active: { bg: "ink.100" },
  };
}

const customTheme = extendTheme({
  config,
  semanticTokens: {
    colors: {
      canvas: { default: light[100], _dark: DARK_SURFACES.canvas },
      surface: { default: light[200], _dark: DARK_SURFACES.surface },
      surfaceRaised: { default: light[200], _dark: DARK_SURFACES.surfaceRaised },
      tooltipBg: { default: ink[800], _dark: DARK_SURFACES.tooltip },
      // Sticky header: translucent over the page in dark mode (with a blur in Header).
      headerBg: { default: light[200], _dark: rgba(DARK_SURFACES.canvas, 0.8) },
      fieldBorder: { default: "ink.300", _dark: DARK_NEUTRAL[300] },
      ink: modeScale(ink, DARK_NEUTRAL),
      create: modeScale(create, DARK_NEUTRAL),
      // Chakra's gray, for components: its own dark styles use gray.700 and up as backgrounds.
      neutral: modeScale(chakraTheme.colors.gray, DARK_NEUTRAL),
      light: modeScale(light, { 100: DARK_SURFACES.canvas, 200: DARK_SURFACES.surface }),
      blue: modeScale(brand, DARK_ACCENT),
      brand: modeScale(brand, DARK_ACCENT),
      service: serviceAccents(),
      ...Object.fromEntries(ACCENTS.map((c) => [c, accentScale(chakraTheme.colors[c])])),
    },
  },
  colors: {
    ink,
    brand,
    blue: brand,
    primary: ink,
    light,
    dark: {
      100: "#0F172A",
      200: "#1E293B",
    },
    create,
  },
  fonts: {
    heading: FONT,
    body: FONT,
    mono: MONO_FONT,
  },
  radii: {
    sm: "6px",
    md: "8px",
    lg: "12px",
    xl: "16px",
  },
  shadows: {
    outline: FOCUS_RING,
    xs: "0 1px 2px rgba(16, 24, 40, 0.05)",
  },
  components: {
    Heading: {
      baseStyle: {
        color: "ink.800",
        fontWeight: "600",
        letterSpacing: "-0.025em",
        lineHeight: "1.25",
      },
    },
    Text: {
      baseStyle: {
        color: "ink.700",
        letterSpacing: "-0.01em",
      },
    },
    Button: {
      defaultProps: {
        colorScheme: "ink",
      },
      baseStyle: {
        fontWeight: "500",
        borderRadius: "md",
        letterSpacing: "-0.01em",
        cursor: "pointer",
        transition: "background-color 0.15s ease, border-color 0.15s ease, box-shadow 0.15s ease, color 0.15s ease",
        _disabled: { cursor: "not-allowed" },
      },
      variants: {
        solid: (props: { colorScheme?: string }) => buttonSolid(props.colorScheme),
        outline: (props: { colorScheme?: string }) => buttonOutline(props.colorScheme),
        ghost: (props: { colorScheme?: string }) => {
          const c = props.colorScheme ?? "ink";
          if (GHOST_SEMANTIC.has(c)) {
            return {
              color: `${c}.600`,
              _hover: { bg: `${c}.50` },
              _active: { bg: `${c}.100` },
            };
          }
          return {
            color: "ink.700",
            _hover: { bg: "ink.50" },
            _active: { bg: "ink.100" },
          };
        },
        // Chakra's dark link text is ${c}.200, near-black for ink.
        link: (props: { colorScheme?: string }) =>
          (props.colorScheme ?? "ink") === "ink" ? { _dark: { color: "ink.700" } } : {},
      },
    },
    Tabs: {
      defaultProps: {
        colorScheme: "blue",
      },
      variants: {
        enclosed: {
          root: {
            width: "100%",
          },
          tablist: {
            width: "100%",
            mb: 0,
            borderBottom: "1px solid",
            borderColor: "ink.200",
          },
          tab: {
            mb: 0,
            border: "1px solid",
            borderColor: "transparent",
            borderBottom: "none",
            borderTopRadius: "md",
            _selected: {
              color: "blue.600",
              bg: "surface",
              borderColor: "ink.200",
              borderBottomColor: "surface",
              mb: "-1px",
            },
          },
          tabpanel: {
            p: 0,
            pt: 6,
          },
        },
      },
    },
    Checkbox: {
      defaultProps: {
        colorScheme: "blue",
      },
    },
    Radio: {
      defaultProps: {
        colorScheme: "blue",
      },
    },
    Progress: {
      defaultProps: {
        colorScheme: "blue",
      },
    },
    Badge: {
      baseStyle: {
        fontWeight: "600",
        letterSpacing: "0.02em",
      },
    },
    Breadcrumb: {
      baseStyle: {
        link: {
          _focusVisible: {
            boxShadow: FOCUS_RING,
            borderRadius: "sm",
          },
        },
      },
    },
    Select: {
      defaultProps: {
        size: "md",
        variant: "outline",
      },
      variants: { outline: { field: OUTLINE_FIELD } },
      baseStyle: {
        field: {
          color: "ink.800",
          bg: "surface",
          borderColor: "ink.200",
          borderRadius: "md",
          _placeholder: {
            color: "ink.400",
          },
          _focus: {
            borderColor: "blue.500",
            boxShadow: FOCUS_RING,
          },
          _readOnly: {
            bg: "ink.50",
            borderColor: "ink.200",
            cursor: "default",
          },
          _disabled: {
            bg: "ink.50",
            color: "ink.500",
          },
        },
      },
    },
    Input: {
      defaultProps: {
        size: "md",
        variant: "outline",
      },
      variants: { outline: { field: OUTLINE_FIELD } },
      baseStyle: {
        field: {
          color: "ink.800",
          bg: "surface",
          borderColor: "ink.200",
          borderRadius: "md",
          _placeholder: {
            color: "ink.400",
          },
          _focus: {
            borderColor: "blue.500",
            boxShadow: FOCUS_RING,
          },
          _readOnly: {
            bg: "ink.50",
            borderColor: "ink.200",
            cursor: "default",
          },
          _disabled: {
            bg: "ink.50",
            color: "ink.500",
          },
        },
      },
    },
    Textarea: {
      defaultProps: {
        size: "md",
        variant: "outline",
      },
      variants: { outline: OUTLINE_FIELD },
      baseStyle: {
        color: "ink.800",
        bg: "surface",
        borderColor: "ink.200",
        borderRadius: "md",
        _placeholder: {
          color: "ink.400",
        },
        _focus: {
          borderColor: "blue.500",
          boxShadow: FOCUS_RING,
        },
        _readOnly: {
          bg: "ink.50",
          borderColor: "ink.200",
          cursor: "default",
        },
      },
    },
    FormLabel: {
      baseStyle: {
        fontWeight: "600",
        color: "ink.700",
        mb: 1.5,
        letterSpacing: "-0.01em",
        requiredIndicator: {
          color: "red.500",
          ml: "2px",
        },
      },
    },
    Modal: {
      baseStyle: {
        overlay: {
          bg: "blackAlpha.600",
        },
        dialog: {
          bg: "surfaceRaised",
        },
        content: {
          borderRadius: "lg",
          border: "1px solid",
          borderColor: "ink.200",
        },
        header: {
          fontWeight: "700",
          color: "ink.800",
          pb: 3,
          letterSpacing: "-0.02em",
        },
        footer: {
          pt: 2,
          gap: 3,
        },
        body: {
          pt: 2,
        },
      },
    },
    Card: {
      baseStyle: {
        container: {
          bg: "surface",
          borderColor: "ink.200",
          borderRadius: "lg",
          boxShadow: "xs",
          transition: "border-color 0.15s ease, box-shadow 0.15s ease",
          _dark: { boxShadow: "inset 0 1px 0 rgba(255, 255, 255, 0.04)" },
          _hover: {
            borderColor: "ink.300",
            boxShadow: "sm",
          },
        },
      },
    },
    FormHelperText: {
      baseStyle: {
        fontSize: "xs",
        color: "ink.500",
        mt: 1,
        lineHeight: "1.45",
      },
    },
    FormErrorMessage: {
      baseStyle: {
        fontSize: "xs",
        mt: 1,
        lineHeight: "1.4",
      },
    },
    Table: {
      variants: {
        simple: {
          th: {
            fontSize: "11.5px",
            letterSpacing: "0.05em",
            textTransform: "uppercase",
            color: "ink.500",
            fontWeight: "600",
            borderColor: "ink.200",
            bg: "ink.50",
          },
          td: {
            fontSize: "sm",
            color: "ink.700",
            borderColor: "ink.200",
          },
        },
      },
      defaultProps: {
        variant: "simple",
        size: "sm",
      },
    },
    CloseButton: {
      baseStyle: {
        _focus: {
          boxShadow: "none",
        },
        _focusVisible: {
          boxShadow: "outline",
        },
      },
    },
    Tooltip: {
      baseStyle: {
        fontSize: "xs",
        borderRadius: "md",
        bg: "tooltipBg",
        color: "white",
        px: 2,
        py: 1,
      },
    },
    Tag: {
      // Chakra's dark Tag uses ink.200 for text (subtle) or background (solid), near-black here.
      variants: {
        subtle: (props: { colorScheme?: string }) =>
          props.colorScheme === "ink" ? { container: { _dark: { color: "ink.700" } } } : {},
        solid: (props: { colorScheme?: string }) =>
          props.colorScheme === "ink" ? { container: { _dark: { bg: "ink.300", color: "ink.800" } } } : {},
      },
      defaultProps: {
        colorScheme: "ink",
      },
    },
    Menu: {
      baseStyle: {
        list: {
          bg: "surfaceRaised",
          borderColor: "ink.200",
          borderRadius: "md",
          boxShadow: "md",
          py: 1,
        },
        item: {
          fontSize: "sm",
          color: "ink.700",
          _hover: { bg: "ink.50" },
          _focus: { bg: "ink.50" },
          // Chakra's dark item background (--menu-bg) is gray.700; the raised surface instead.
          _dark: { "--menu-bg": "var(--chakra-colors-surfaceRaised)", _hover: { bg: "ink.100" }, _focus: { bg: "ink.100" } },
        },
      },
    },
    Alert: {
      baseStyle: {
        container: {
          borderRadius: "md",
        },
        title: {
          fontWeight: "600",
        },
      },
      variants: {
        subtle: (props: { status?: string }) => {
          const p = alertPalette(props.status);
          return {
            container: { bg: p.bg, color: p.fg },
            icon: { color: p.accent },
            title: { color: p.fg },
            description: { color: p.fg },
          };
        },
        "left-accent": (props: { status?: string }) => {
          const p = alertPalette(props.status);
          return {
            container: {
              bg: p.bg,
              color: p.fg,
              borderLeft: "3px solid",
              borderColor: p.accent,
            },
            icon: { color: p.accent },
            title: { color: p.fg },
            description: { color: p.fg },
          };
        },
        solid: (props: { status?: string }) => {
          const p = alertPalette(props.status);
          return {
            container: { bg: p.accent, color: "white", _dark: { bg: p.solid } },
            icon: { color: "white" },
            title: { color: "white" },
            description: { color: "white" },
          };
        },
      },
      defaultProps: {
        variant: "subtle",
      },
    },
    // Chakra's dark defaults for these are gray.700 (slate); the black theme's raised surface instead.
    Drawer: {
      baseStyle: { dialog: { bg: "surfaceRaised" } },
    },
    Popover: {
      baseStyle: { content: { bg: "surfaceRaised", borderColor: "ink.200" } },
    },
    NumberInput: {
      variants: { outline: { field: OUTLINE_FIELD } },
    },
    Spinner: {
      defaultProps: {
        color: "blue.600",
        emptyColor: "ink.100",
      },
    },
  },
  styles: {
    global: {
      body: {
        bg: "canvas",
        color: "ink.700",
        textRendering: "optimizeLegibility",
        transition: "background-color 0.2s ease, color 0.2s ease",
      },
      "::selection": {
        bg: rgba(INDIGO, 0.3),
      },
      a: {
        color: "blue.600",
        _hover: {
          textDecoration: "underline",
        },
      },
    },
  },
});

export default customTheme;
