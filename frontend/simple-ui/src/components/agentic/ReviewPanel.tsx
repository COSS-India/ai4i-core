import { Box, Button, FormControl, FormErrorMessage, HStack, Text, Textarea, VStack } from "@chakra-ui/react";
import React, { useState } from "react";
import FieldLabel from "../common/FieldLabel";
import { useRegistryLimits } from "../../hooks/useAgentRegistry";
import type { LimitsScope, ReviewBody } from "../../services/agentRegistryService";

type ReviewPanelProps = {
  /** Why approval isn't possible yet (no passing test, ...); null when it is. */
  approveBlockedReason: string | null;
  isSaving: boolean;
  onReview: (body: ReviewBody) => void | Promise<void>;
  /** The page's area, for the limits request: "tools" or "agents". */
  scope: LimitsScope;
};

/**
 * The reviewer's decision. Approving publishes; rejecting needs a comment that
 * says what to fix. The newest test decides whether approval is possible.
 */
export default function ReviewPanel({ approveBlockedReason, isSaving, onReview, scope }: Readonly<ReviewPanelProps>) {
  const commentMax = useRegistryLimits(scope).data?.review_comment_max_chars;
  const [comment, setComment] = useState("");
  const [rejectTried, setRejectTried] = useState(false);
  const trimmed = comment.trim();
  const commentError = rejectTried && !trimmed ? "Say why it failed: the owner sees this comment." : null;

  return (
    <VStack align="stretch" spacing={3}>
      <FormControl isInvalid={!!commentError}>
        <FieldLabel>Review comment</FieldLabel>
        <Textarea
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          maxLength={commentMax}
          rows={3}
          placeholder="Required to reject; optional when approving."
        />
        {commentError ? <FormErrorMessage>{commentError}</FormErrorMessage> : null}
      </FormControl>
      {approveBlockedReason ? (
        <Text fontSize="sm" color="ink.500">
          {approveBlockedReason}
        </Text>
      ) : null}
      <HStack spacing={2} justify="flex-end">
        <Button
          size="sm"
          variant="outline"
          colorScheme="red"
          isDisabled={isSaving}
          onClick={() => {
            setRejectTried(true);
            if (trimmed) void onReview({ decision: "reject", comment: trimmed });
          }}
        >
          Reject
        </Button>
        <Box>
          <Button
            size="sm"
            colorScheme="green"
            isDisabled={isSaving || approveBlockedReason !== null}
            isLoading={isSaving}
            loadingText="Saving..."
            onClick={() => void onReview({ decision: "approve", ...(trimmed ? { comment: trimmed } : {}) })}
          >
            Approve and publish
          </Button>
        </Box>
      </HStack>
    </VStack>
  );
}
