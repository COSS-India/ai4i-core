import {
  Box,
  Code,
  Heading,
  Link,
  ListItem,
  OrderedList,
  Table,
  TableContainer,
  Tbody,
  Td,
  Text,
  Th,
  Thead,
  Tr,
  UnorderedList,
} from "@chakra-ui/react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";

const COMPONENTS: Components = {
  p: ({ children }) => <Text mb={2} _last={{ mb: 0 }}>{children}</Text>,
  h1: ({ children }) => <Heading as="h3" size="sm" mt={3} mb={2}>{children}</Heading>,
  h2: ({ children }) => <Heading as="h4" size="sm" mt={3} mb={2}>{children}</Heading>,
  h3: ({ children }) => <Heading as="h5" size="xs" mt={3} mb={1}>{children}</Heading>,
  ul: ({ children }) => <UnorderedList mb={2} pl={1} spacing={0.5}>{children}</UnorderedList>,
  ol: ({ children }) => <OrderedList mb={2} pl={1} spacing={0.5}>{children}</OrderedList>,
  li: ({ children }) => <ListItem>{children}</ListItem>,
  // The text of a link in untrusted Markdown can name a different site: the title shows where it goes.
  a: ({ href, children }) => (
    <Link href={href} title={href} color="blue.600" isExternal rel="noopener noreferrer">
      {children}
    </Link>
  ),
  // An image would load its URL as soon as it renders (a tracking pixel); show it as a link instead.
  img: ({ src, alt }) => {
    const href = typeof src === "string" ? src : undefined;
    return (
      <Link href={href} title={href} color="blue.600" isExternal rel="noopener noreferrer">
        {alt || href}
      </Link>
    );
  },
  pre: ({ children }) => (
    <Box
      as="pre"
      bg="ink.50"
      borderRadius="md"
      p={2}
      mb={2}
      overflowX="auto"
      fontSize="xs"
      sx={{ "& code": { bg: "transparent", p: 0, fontSize: "inherit", whiteSpace: "pre" } }}
    >
      {children}
    </Box>
  ),
  code: ({ children }) => <Code fontSize="0.9em">{children}</Code>,
  table: ({ children }) => (
    <TableContainer mb={2} borderWidth="1px" borderColor="ink.200" borderRadius="md">
      <Table size="sm">{children}</Table>
    </TableContainer>
  ),
  thead: ({ children }) => <Thead>{children}</Thead>,
  tbody: ({ children }) => <Tbody>{children}</Tbody>,
  tr: ({ children }) => <Tr>{children}</Tr>,
  th: ({ children }) => <Th>{children}</Th>,
  td: ({ children }) => <Td>{children}</Td>,
};

/** Renders model-written markdown. Raw HTML in the text is shown as text, never rendered. */
export default function Markdown({ children }: Readonly<{ children: string }>) {
  return (
    <Box wordBreak="break-word">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={COMPONENTS}>
        {children}
      </ReactMarkdown>
    </Box>
  );
}
