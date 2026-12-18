import { Box, HStack, Input, Text } from "@chakra-ui/react";
import React from "react";

type FileInputFieldProps = {
  id: string;
  /** Passed to the native input, e.g. ".py,text/x-python". */
  accept: string;
  /** Name of the chosen file; empty shows the placeholder. */
  fileName: string;
  placeholder: string;
  onChange: (event: React.ChangeEvent<HTMLInputElement>) => void;
  isDisabled?: boolean;
  isInvalid?: boolean;
  inputRef?: React.Ref<HTMLInputElement>;
};

/**
 * Single-file picker styled like a text input: a "Browse" chip and the chosen
 * file's name. The native input covers the whole box, so a click anywhere opens
 * the picker. Pair it with a FieldLabel whose htmlFor is `id`.
 */
export default function FileInputField({
  id,
  accept,
  fileName,
  placeholder,
  onChange,
  isDisabled = false,
  isInvalid = false,
  inputRef,
}: Readonly<FileInputFieldProps>) {
  return (
    <Box
      position="relative"
      h="40px"
      borderWidth="1px"
      borderColor={isInvalid ? "red.500" : "ink.200"}
      borderRadius="md"
      bg="white"
      opacity={isDisabled ? 0.6 : 1}
      _focusWithin={{
        borderColor: "blue.500",
        boxShadow: "0 0 0 1px var(--chakra-colors-blue-500)",
      }}
    >
      <Input
        id={id}
        ref={inputRef}
        type="file"
        accept={accept}
        onChange={onChange}
        disabled={isDisabled}
        position="absolute"
        top={0}
        left={0}
        w="full"
        h="full"
        opacity={0}
        p={0}
        m={0}
        cursor={isDisabled ? "not-allowed" : "pointer"}
        zIndex={1}
        sx={{ "&::file-selector-button": { display: "none" } }}
      />
      <HStack h="full" px={2} spacing={3} pointerEvents="none">
        <Text
          as="span"
          px={3}
          h="28px"
          display="inline-flex"
          alignItems="center"
          flexShrink={0}
          borderWidth="1px"
          borderColor="ink.200"
          borderRadius="md"
          bg="ink.50"
          fontSize="sm"
          fontWeight="600"
          color="ink.800"
        >
          Browse
        </Text>
        <Text fontSize="sm" color={fileName ? "ink.800" : "ink.500"} noOfLines={1}>
          {fileName || placeholder}
        </Text>
      </HStack>
    </Box>
  );
}
